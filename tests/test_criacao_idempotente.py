"""Criação de empresa e de consumidor com `Idempotency-Key`, escopo e prazo da chave nova, listagem e vínculo neutro."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.consumidores.escopos import ESCOPOS_CONSUMIDOR_PADRAO
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.consumidor import (
    Consumidor,
    CredencialConsumidor,
    CriacaoIdempotente,
    VinculoConsumidor,
)
from app.db.models.tenant import Tenant
from sqlalchemy import func, select, update

from tests.consumidor_comum import CAB_ADMIN, criar_consumidor, criar_tenant, ligar_admin

EMPRESA = {
    "slug": "padaria",
    "nome": "Padaria",
    "webhook_url": "https://destino.exemplo.com/hook",
}
CONTA = {"slug": "conta-nova", "nome": "Conta", "escopos": ["leitura", "tenants"]}
OPERACIONAIS = ["leitura", "emissao", "eventos", "recebidos"]


@pytest.fixture
async def dono(cliente, app_teste):
    ligar_admin(app_teste)
    yield await criar_consumidor(cliente, "dono")
    app_teste.dependency_overrides.clear()


async def _empresa(cliente, cab: dict, chave: str | None = "criar-padaria", **corpo: Any) -> Any:
    extra = {"Idempotency-Key": chave} if chave else {}
    return await cliente.post(
        "/v1/consumidor/tenants", json={**EMPRESA, **corpo}, headers={**cab, **extra}
    )


async def _conta(cliente, chave: str = "criar-conta-1", **corpo: Any) -> Any:
    return await cliente.post(
        "/v1/admin/consumidores",
        json={**CONTA, **corpo},
        headers={**CAB_ADMIN, "Idempotency-Key": chave},
    )


async def _vale(cliente, chave: str, rota: str = "/v1/emissoes") -> bool:
    return (await cliente.get(rota, headers={"X-API-Key": chave})).status_code == 200


async def _envelhecer(sessao_db) -> None:
    await sessao_db.execute(
        update(CriacaoIdempotente).values(created_at=datetime.now(UTC) - timedelta(minutes=16))
    )
    await sessao_db.commit()


class TestEmpresa:
    async def test_repeticao_repoe_a_chave_perdida_e_anula_a_anterior(
        self, cliente, sessao_db, dono
    ) -> None:
        primeira = await _empresa(cliente, dono["cab"])
        repetida = await _empresa(cliente, dono["cab"])

        assert primeira.status_code == 201 and primeira.json()["ja_existia"] is False
        assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
        assert repetida.headers["cache-control"] == "no-store"
        antes, depois = primeira.json(), repetida.json()
        assert depois["id"] == antes["id"]
        assert depois["api_key_escopos"] == antes["api_key_escopos"] == OPERACIONAIS
        assert depois["api_key"] and depois["api_key"] != antes["api_key"]
        assert depois["webhook_secret"] and depois["webhook_secret"] != antes["webhook_secret"]
        assert not await _vale(cliente, antes["api_key"])
        # A terceira ainda repõe: a segunda também nunca foi usada.
        terceira = (await _empresa(cliente, dono["cab"])).json()
        assert terceira["api_key"] and not await _vale(cliente, depois["api_key"])
        assert await _vale(cliente, terceira["api_key"])
        assert await sessao_db.scalar(select(func.count()).select_from(Tenant)) == 1
        eventos = (
            await sessao_db.scalars(
                select(AuditoriaEvento).where(
                    AuditoriaEvento.acao == "tenant.repor_chave_da_criacao"
                )
            )
        ).all()
        assert {(e.detalhe["prefixo_anterior"], e.detalhe["prefixo_novo"]) for e in eventos} == {
            (antes["api_key_prefix"], depois["api_key_prefix"]),
            (depois["api_key_prefix"], terceira["api_key_prefix"]),
        }

    async def test_chave_ja_usada_nao_e_trocada(self, cliente, dono) -> None:
        primeira = (await _empresa(cliente, dono["cab"])).json()
        assert await _vale(cliente, primeira["api_key"])
        repetida = await _empresa(cliente, dono["cab"])
        assert repetida.status_code == 200
        assert repetida.json()["api_key"] is None and repetida.json()["webhook_secret"] is None
        assert repetida.json()["api_key_prefix"] == primeira["api_key_prefix"]
        assert await _vale(cliente, primeira["api_key"])

    async def test_chave_recusada_por_escopo_tambem_esta_em_uso(self, cliente, dono) -> None:
        corpo = {"escopos": ["emissao"]}
        primeira = (await _empresa(cliente, dono["cab"], **corpo)).json()
        vizinha = (await _empresa(cliente, dono["cab"], "criar-vizinha", slug="vizinha")).json()
        cab = {"X-API-Key": primeira["api_key"]}
        assert (await cliente.get("/v1/emissoes", headers=cab)).status_code == 403
        assert (await _empresa(cliente, dono["cab"], **corpo)).json()["api_key"] is None
        assert (await cliente.get("/v1/emissoes", headers=cab)).status_code == 403, "ainda vale"
        outra = await _empresa(cliente, dono["cab"], "criar-vizinha", slug="vizinha")
        assert outra.json()["api_key"] and outra.json()["id"] == vizinha["id"], "só a que chegou"

    async def test_chave_recusada_pela_cota_tambem_esta_em_uso(
        self, cliente, dono, monkeypatch
    ) -> None:
        from app.consumidores import cota
        from app.core.ratelimit import ResultadoLimite

        primeira = (await _empresa(cliente, dono["cab"])).json()
        cab = {"X-API-Key": primeira["api_key"]}

        async def esgotada(*_args: Any) -> None:
            raise cota.LimiteDoConsumidor(
                ResultadoLimite(False, total=2, limite=1, restante=0, retry_after_s=1)
            )

        with monkeypatch.context() as trecho:
            trecho.setattr(cota, "verificar", esgotada)
            assert (await cliente.get("/v1/emissoes", headers=cab)).status_code == 429
        assert (await _empresa(cliente, dono["cab"])).json()["api_key"] is None
        assert await _vale(cliente, primeira["api_key"])

    async def test_so_a_credencial_que_criou_recebe_a_reposicao(self, cliente, dono) -> None:
        outra = await cliente.post(
            f"/v1/admin/consumidores/{dono['id']}/credenciais",
            json={"nome": "outra", "escopos": ["tenants"]},
            headers=CAB_ADMIN,
        )
        primeira = (await _empresa(cliente, dono["cab"])).json()
        pela_outra = await _empresa(cliente, {"X-API-Key": outra.json()["chave"]})
        assert pela_outra.status_code == 200 and pela_outra.json()["id"] == primeira["id"]
        assert pela_outra.json()["api_key"] is None and pela_outra.json()["webhook_secret"] is None
        reposta = (await _empresa(cliente, dono["cab"])).json()
        assert reposta["api_key"] and not await _vale(cliente, primeira["api_key"])

    async def test_criacao_antiga_nao_repoe(self, cliente, sessao_db, dono) -> None:
        primeira = (await _empresa(cliente, dono["cab"])).json()
        await _envelhecer(sessao_db)
        assert (await _empresa(cliente, dono["cab"])).json()["api_key"] is None
        assert await _vale(cliente, primeira["api_key"])

    @pytest.mark.parametrize("acao", ["chave", "revogar-chave"])
    async def test_chave_trocada_ou_revogada_nao_volta_pela_repeticao(
        self, cliente, dono, acao
    ) -> None:
        primeira = (await _empresa(cliente, dono["cab"])).json()
        corpo = {"escopos": ["leitura"], "dias_validade": None} if acao == "chave" else None
        ato = await cliente.post(
            f"/v1/admin/tenants/{primeira['id']}/{acao}", json=corpo, headers=CAB_ADMIN
        )
        assert ato.status_code in (200, 201)
        assert (await _empresa(cliente, dono["cab"])).json()["api_key"] is None
        if acao == "chave":
            assert await _vale(cliente, ato.json()["api_key"])

    @pytest.mark.parametrize("mudanca", [{"nome": "Outra"}, {"escopos": ["leitura"]}])
    async def test_outro_corpo_e_conflito_e_nada_muda(self, cliente, dono, mudanca) -> None:
        primeira = (await _empresa(cliente, dono["cab"])).json()
        outra = await _empresa(cliente, dono["cab"], **mudanca)
        assert outra.status_code == 409 and outra.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
        assert "criar-padaria" not in outra.text
        assert await _vale(cliente, primeira["api_key"])

    async def test_a_chave_e_de_quem_pede_e_sem_ela_o_slug_repetido_e_409(
        self, cliente, dono
    ) -> None:
        primeira = (await _empresa(cliente, dono["cab"])).json()
        vizinho = await criar_consumidor(cliente, "vizinho")
        do_vizinho = await _empresa(cliente, vizinho["cab"])
        assert do_vizinho.status_code == 201 and primeira["id"] not in do_vizinho.text
        assert (await _empresa(cliente, dono["cab"], None)).status_code == 409
        assert (await _empresa(cliente, dono["cab"], "outra-chave-1")).status_code == 409
        assert (await _empresa(cliente, dono["cab"], "curta")).status_code == 422
        assert await _vale(cliente, primeira["api_key"])

    async def test_simultaneas_criam_uma_empresa_so(self, cliente, sessao_db, dono) -> None:
        respostas = await asyncio.gather(*(_empresa(cliente, dono["cab"]) for _ in range(6)))
        assert sorted(r.status_code for r in respostas) == [200] * 5 + [201]
        assert len({r.json()["id"] for r in respostas}) == 1
        valem = [await _vale(cliente, r.json()["api_key"]) for r in respostas]
        assert sum(valem) == 1, "uma chave viva, a da última a gravar"
        assert await sessao_db.scalar(select(func.count()).select_from(Tenant)) == 1

    async def test_trava_ocupada_pede_para_repetir(self, cliente, dono, monkeypatch) -> None:
        from app.consumidores.criacao import Pedido
        from app.consumidores.schemas import TenantDoConsumidorIn
        from app.core import idempotencia
        from app.db.session import obter_sessionmaker

        monkeypatch.setattr(idempotencia, "ESPERA_MAXIMA_S", 0.2)
        pedido = Pedido.de(
            uuid.UUID(dono["id"]),
            "criar-padaria",
            "/v1/consumidor/tenants",
            TenantDoConsumidorIn(**EMPRESA),
            pedida_por="outra",
        )
        async with obter_sessionmaker()() as outra:
            assert await pedido.anterior(outra) is None
            ocupada = await _empresa(cliente, dono["cab"])
        assert ocupada.status_code == 409
        assert ocupada.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert ocupada.headers["retry-after"] == "1" and "criar-padaria" not in ocupada.text
        assert (await _empresa(cliente, dono["cab"])).status_code == 201

    async def test_escopos_e_prazo_da_chave_nova(self, cliente, sessao_db, dono) -> None:
        curta = await cliente.post(
            f"/v1/admin/consumidores/{dono['id']}/credenciais",
            json={"nome": "curta", "escopos": ["tenants"], "dias_validade": 5},
            headers=CAB_ADMIN,
        )
        cab, prazo = {"X-API-Key": curta.json()["chave"]}, curta.json()["expira_em"]

        herdada = await _empresa(cliente, cab, slug="herdada", escopos=["leitura"])
        assert herdada.json()["api_key_escopos"] == ["leitura"]
        assert herdada.json()["api_key_expira_em"] == prazo
        assert (
            await _empresa(cliente, cab, None, slug="longa", dias_validade=6)
        ).status_code == 403
        assert await sessao_db.scalar(select(func.count()).select_from(Tenant)) == 1
        menor = await _empresa(cliente, cab, None, slug="menor", dias_validade=2)
        assert menor.json()["api_key_expira_em"] < prazo
        reposta = await _empresa(cliente, cab, slug="herdada", escopos=["leitura"])
        assert reposta.json()["api_key"] and reposta.json()["api_key_escopos"] == ["leitura"]
        assert reposta.json()["api_key_expira_em"] == prazo
        for escopos in (["producao"], [], ["webhook"]):
            recusada = await _empresa(cliente, cab, None, slug="recusada", escopos=escopos)
            assert recusada.status_code == 422, escopos


class TestConsumidor:
    async def test_repeticao_repoe_a_credencial_perdida(self, cliente, sessao_db, dono) -> None:
        primeira, repetida = await _conta(cliente), await _conta(cliente)

        assert (primeira.status_code, repetida.status_code) == (201, 200)
        antes, depois = primeira.json(), repetida.json()
        assert depois["ja_existia"] and depois["id"] == antes["id"]
        assert depois["credencial"]["escopos"] == ["leitura", "tenants"]
        assert not await _vale(cliente, antes["credencial"]["chave"], "/v1/consumidor")
        assert await _vale(cliente, depois["credencial"]["chave"], "/v1/consumidor")
        # Agora ela está em uso.
        terceira = await _conta(cliente)
        assert terceira.status_code == 200 and terceira.json()["credencial"] is None
        assert await _vale(cliente, depois["credencial"]["chave"], "/v1/consumidor")
        vivas = await sessao_db.scalar(
            select(func.count())
            .select_from(CredencialConsumidor)
            .where(
                CredencialConsumidor.consumidor_id == uuid.UUID(antes["id"]),
                CredencialConsumidor.revogada_em.is_(None),
            )
        )
        assert vivas == 1
        [evento] = (
            await sessao_db.scalars(
                select(AuditoriaEvento).where(AuditoriaEvento.acao == "consumidor.credencial.repor")
            )
        ).all()
        assert evento.detalhe == {
            "prefixo_anterior": antes["credencial"]["prefixo"],
            "prefixo_novo": depois["credencial"]["prefixo"],
        }

    async def test_so_o_operador_que_criou_recebe_a_reposicao(
        self, cliente, sessao_db, dono
    ) -> None:
        primeira = (await _conta(cliente)).json()
        await sessao_db.execute(update(CriacaoIdempotente).values(pedida_por="usuario:outro"))
        await sessao_db.commit()
        assert (await _conta(cliente)).json()["credencial"] is None
        assert await _vale(cliente, primeira["credencial"]["chave"], "/v1/consumidor")

    async def test_antiga_ou_revogada_nao_repoe_e_outro_corpo_e_conflito(
        self, cliente, sessao_db, dono
    ) -> None:
        primeira = (await _conta(cliente)).json()
        outro = await _conta(cliente, nome="Outro nome")
        assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
        await _envelhecer(sessao_db)
        assert (await _conta(cliente)).json()["credencial"] is None
        assert await _vale(cliente, primeira["credencial"]["chave"], "/v1/consumidor")

        outra = (await _conta(cliente, "criar-conta-2", slug="conta-dois")).json()
        await sessao_db.execute(
            update(CredencialConsumidor)
            .where(CredencialConsumidor.id == uuid.UUID(outra["credencial"]["id"]))
            .values(revogada_em=datetime.now(UTC))
        )
        await sessao_db.commit()
        repetida = await _conta(cliente, "criar-conta-2", slug="conta-dois")
        assert repetida.status_code == 200 and repetida.json()["credencial"] is None

    async def test_simultaneas_criam_um_so(self, cliente, sessao_db, dono) -> None:
        respostas = await asyncio.gather(*(_conta(cliente) for _ in range(5)))
        assert sorted(r.status_code for r in respostas) == [200] * 4 + [201]
        assert len({r.json()["id"] for r in respostas}) == 1
        achados = (
            select(func.count()).select_from(Consumidor).where(Consumidor.slug == "conta-nova")
        )
        assert await sessao_db.scalar(achados) == 1

    async def test_escopo_novo_so_entra_quando_pedido(self, cliente, dono) -> None:
        criado = await cliente.post(
            "/v1/admin/consumidores",
            json={"slug": "sem-escopos", "nome": "Conta"},
            headers=CAB_ADMIN,
        )
        escopos = criado.json()["credencial"]["escopos"]
        assert escopos == ["leitura", "tenants", "vinculos", "credenciais", "webhooks"]
        assert escopos == list(ESCOPOS_CONSUMIDOR_PADRAO)
        # Quem não tem `chaves` não o concede a si mesmo.
        pedido = await cliente.post(
            "/v1/consumidor/credenciais",
            json={"nome": "mais", "escopos": ["chaves"]},
            headers=dono["cab"],
        )
        assert pedido.status_code == 403

    async def test_listagem_em_pagina_e_por_slug(self, cliente, dono) -> None:
        for n in range(3):
            await criar_consumidor(cliente, f"conta-{n}")
        rota = "/v1/admin/consumidores"

        async def slugs(**parametros: Any) -> tuple[int, list[str]]:
            resposta = await cliente.get(rota, params=parametros, headers=CAB_ADMIN)
            assert resposta.status_code == 200, resposta.text
            assert "chave" not in resposta.text
            return resposta.json()["total"], [i["slug"] for i in resposta.json()["itens"]]

        total, todos = await slugs()
        assert total == len(todos) == 5 and todos[-3:] == ["conta-0", "conta-1", "conta-2"]
        assert await slugs(limite=2, deslocamento=3) == (5, todos[3:])
        assert await slugs(slug="conta-1") == (1, ["conta-1"])
        assert await slugs(slug="nao-existe") == (0, [])
        assert (await cliente.get(rota)).status_code == 401
        assert (await cliente.get(rota, headers=dono["cab"])).status_code == 401
        muitos = await cliente.get(rota, params={"limite": 201}, headers=CAB_ADMIN)
        assert muitos.status_code == 422

    async def test_tenants_do_consumidor_em_pagina_e_por_slug(self, cliente, dono) -> None:
        meus = [await criar_tenant(cliente, dono) for _ in range(3)]
        vizinho = await criar_consumidor(cliente, "vizinho")
        alheio = await criar_tenant(cliente, vizinho)

        async def ids(**parametros: Any) -> list[str]:
            resposta = await cliente.get(
                "/v1/consumidor/tenants", params=parametros, headers=dono["cab"]
            )
            return [t["id"] for t in resposta.json()]

        todos = [t["id"] for t in meus]
        assert await ids() == todos
        assert await ids(limite=2) == todos[:2] and await ids(limite=2, deslocamento=2) == todos[2:]
        assert await ids(slug=meus[1]["slug"]) == [todos[1]]
        assert await ids(slug=alheio["slug"]) == []


class TestVinculoNeutro:
    """A autorização responde igual para o identificador que existe e para o que não existe."""

    @pytest.fixture
    async def tenant(self, cliente, dono):
        return await criar_tenant(cliente, dono)

    async def _autorizar(self, cliente, tenant: dict, slug: str, **corpo: Any) -> Any:
        return await cliente.post(
            "/v1/me/vinculos",
            json={"consumidor": slug, "escopos": ["leitura"], **corpo},
            headers=tenant["cab"],
        )

    @staticmethod
    def _sem_identidade(corpo: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in corpo.items() if k not in {"id", "consumidor", "created_at"}}

    async def test_autorizar_repetir_listar_e_revogar_sao_iguais_nos_dois_casos(
        self, cliente, dono, tenant
    ) -> None:
        await criar_consumidor(cliente, "existe")
        vistos = []
        for slug in ("existe", "nao-existe"):
            criado = await self._autorizar(cliente, tenant, slug)
            repetido = await self._autorizar(cliente, tenant, slug)
            lista = await cliente.get("/v1/me/vinculos", headers=tenant["cab"])
            [da_lista] = [v for v in lista.json() if v["consumidor"] == slug]
            revogado = await cliente.delete(
                f"/v1/me/vinculos/{criado.json()['id']}", headers=tenant["cab"]
            )
            assert criado.json() == da_lista and revogado.json()["revogado_em"]
            de_novo = await self._autorizar(cliente, tenant, slug)
            vistos.append(
                (
                    criado.status_code,
                    self._sem_identidade(criado.json()),
                    repetido.status_code,
                    repetido.json()["detail"],
                    revogado.status_code,
                    de_novo.status_code,
                )
            )
        assert vistos[0] == vistos[1]
        assert vistos[0][0] == 201 and vistos[0][2] == 409 and vistos[0][5] == 201
        assert vistos[0][1]["consumidor_id"] is None

    async def test_o_id_aparece_depois_da_credencial(self, cliente, dono, tenant) -> None:
        parceiro = await criar_consumidor(cliente, "parceiro")
        vinculo = (await self._autorizar(cliente, tenant, "parceiro")).json()
        do_parceiro = (await cliente.get("/v1/consumidor/vinculos", headers=parceiro["cab"])).json()
        assert do_parceiro[0]["consumidor_id"] == parceiro["id"]
        assert do_parceiro[0]["consumidor"] == "parceiro"
        emitida = await cliente.post(
            f"/v1/consumidor/vinculos/{vinculo['id']}/credencial", headers=parceiro["cab"]
        )
        assert emitida.status_code == 200
        [visto] = (await cliente.get("/v1/me/vinculos", headers=tenant["cab"])).json()
        assert visto["consumidor_id"] == parceiro["id"]

    async def test_quem_chega_depois_com_o_identificador_nao_herda_a_autorizacao(
        self, cliente, sessao_db, dono, tenant
    ) -> None:
        pendente = (await self._autorizar(cliente, tenant, "chegou-depois")).json()
        novato = await criar_consumidor(cliente, "chegou-depois")
        assert (await cliente.get("/v1/consumidor/vinculos", headers=novato["cab"])).json() == []
        assert (await cliente.get("/v1/consumidor/tenants", headers=novato["cab"])).json() == []
        emitida = await cliente.post(
            f"/v1/consumidor/vinculos/{pendente['id']}/credencial", headers=novato["cab"]
        )
        assert emitida.status_code == 404
        # A vaga continua ocupada: a chegada dele não aparece para o tenant.
        assert (await self._autorizar(cliente, tenant, "chegou-depois")).status_code == 409
        await cliente.delete(f"/v1/me/vinculos/{pendente['id']}", headers=tenant["cab"])
        assert (await self._autorizar(cliente, tenant, "chegou-depois")).status_code == 201
        assert (
            len((await cliente.get("/v1/consumidor/vinculos", headers=novato["cab"])).json()) == 1
        )

    async def test_pendente_vencida_libera_a_vaga(self, cliente, sessao_db, dono, tenant) -> None:
        prazo = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        await self._autorizar(cliente, tenant, "nao-existe", expira_em=prazo)
        assert (await self._autorizar(cliente, tenant, "nao-existe")).status_code == 409
        await sessao_db.execute(
            update(VinculoConsumidor).values(expira_em=datetime.now(UTC) - timedelta(seconds=1))
        )
        await sessao_db.commit()
        assert (await self._autorizar(cliente, tenant, "nao-existe")).status_code == 201

    @pytest.mark.parametrize("slug", ["existe", "nao-existe"])
    async def test_autorizacoes_simultaneas_gravam_uma(self, cliente, dono, tenant, slug) -> None:
        await criar_consumidor(cliente, "existe")
        respostas = await asyncio.gather(
            *(self._autorizar(cliente, tenant, slug) for _ in range(5))
        )
        assert sorted(r.status_code for r in respostas) == [201] + [409] * 4
