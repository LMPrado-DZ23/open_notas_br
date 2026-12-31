"""Várias chaves por empresa e troca da principal pelo consumidor dono: escopo, prazo, revogação, alcance e corrida."""

from __future__ import annotations

import asyncio
import re
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.api.deps import ROTAS_SO_DO_DONO
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import get_settings
from app.db.empresa_travada import travar_empresa
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.enums import StatusTenant
from app.db.models.tenant import ChaveDeTenant, Tenant
from app.db.session import obter_sessionmaker
from app.main import app as aplicacao
from app.tenants import chaves as servico
from sqlalchemy import select, text, update

from tests.consumidor_comum import (
    CAB_ADMIN,
    CORPO_NFSE,
    criar_consumidor,
    criar_tenant,
    ja_conferida,
    ligar_admin,
    preparar_emissao_nfse,
    vincular,
)

COM_CHAVES = ["leitura", "tenants", "vinculos", "chaves"]
SO_LEITURA = {"nome": "IA do cliente", "escopos": ["leitura"], "dias_validade": 30}
TODOS = ["leitura", "emissao", "eventos", "recebidos", "webhook", "cadastro_fiscal"]
CONFIG = {
    "municipio_ibge": "5200258",
    "regime_inicio": "2020-01-01",
    "uf": "GO",
    "ambiente": "homologacao",
    "codigo_tributacao_nacional": "010501",
    "serie_dps": "1",
    "aliquota_iss": 0.05,
    "simples_nacional": False,
    "regime_tributario": 3,
}


@pytest.fixture
async def cenario(cliente, app_teste):
    ligar_admin(app_teste)
    dono = await criar_consumidor(cliente, "dono", COM_CHAVES)
    yield {"dono": dono, "tenant": await criar_tenant(cliente, dono)}
    app_teste.dependency_overrides.clear()


@pytest.fixture
def teto(monkeypatch):
    def fixar(valor: int) -> None:
        conf = get_settings().model_copy(update={"chaves_ativas_por_empresa": valor})
        monkeypatch.setattr(servico, "get_settings", lambda: conf)

    return fixar


def _cab(chave: str) -> dict[str, str]:
    return {"X-API-Key": chave}


def _base(tenant: dict) -> str:
    return f"/v1/consumidor/tenants/{tenant['id']}"


async def _criar(cliente, cenario: dict, **corpo: Any) -> dict[str, Any]:
    resposta = await cliente.post(
        f"{_base(cenario['tenant'])}/chaves",
        json={**SO_LEITURA, **corpo},
        headers=cenario["dono"]["cab"],
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


async def _trocar(cliente, cenario: dict, **corpo: Any) -> Any:
    return await cliente.post(
        f"{_base(cenario['tenant'])}/rotacionar-chave", json=corpo, headers=cenario["dono"]["cab"]
    )


async def _da_plataforma(cliente, cenario: dict, escopos: list[str], dias: int | None) -> Any:
    resposta = await cliente.post(
        f"/v1/admin/tenants/{cenario['tenant']['id']}/chave",
        json={"escopos": escopos, "dias_validade": dias},
        headers=CAB_ADMIN,
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


async def _revogar_acesso(cliente, cenario: dict, **parametros: Any) -> dict[str, Any]:
    resposta = await cliente.post(
        f"/v1/admin/tenants/{cenario['tenant']['id']}/revogar-chave",
        params=parametros,
        headers=CAB_ADMIN,
    )
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def _le(cliente, chave: str) -> int:
    return (await cliente.get("/v1/emissoes", headers=_cab(chave))).status_code


async def _emite(cliente, chave: str, idempotencia: str = "venda-00001") -> Any:
    return await cliente.post(
        "/v1/emissoes",
        json=CORPO_NFSE,
        headers={**_cab(chave), "Idempotency-Key": idempotencia},
    )


async def _trilha(sessao_db, acao: str) -> list[AuditoriaEvento]:
    return list(
        await sessao_db.scalars(
            select(AuditoriaEvento)
            .where(AuditoriaEvento.acao == acao)
            .order_by(AuditoriaEvento.criado_em)
        )
    )


class TestChaveAdicional:
    async def test_so_leitura_com_prazo_sem_tocar_na_que_emite(
        self, cliente, sessao_db, cenario
    ) -> None:
        principal = cenario["tenant"]["cab"]["X-API-Key"]
        await preparar_emissao_nfse(cliente, _cab(principal))

        chave = await _criar(cliente, cenario)

        assert chave["escopos"] == ["leitura"] and chave["principal_anterior"] is False
        prazo = datetime.fromisoformat(chave["expira_em"]) - datetime.now(UTC)
        assert timedelta(days=29) < prazo <= timedelta(days=30)
        assert await _le(cliente, chave["api_key"]) == 200
        recusada = await _emite(cliente, chave["api_key"])
        assert recusada.status_code == 403
        assert recusada.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert (await _emite(cliente, principal)).status_code == 201

        [evento] = await _trilha(sessao_db, "tenant.chave.criar")
        assert cenario["dono"]["chave"].startswith(evento.ator)
        assert evento.detalhe == {
            "prefixo_novo": chave["prefixo"],
            "status_anterior": "inexistente",
            "status_novo": "ativa",
            "escopos": "leitura",
            "expira_em": chave["expira_em"].replace("Z", "+00:00"),
        }

    async def test_revogar_mata_so_esta_e_repetir_nao_muda(
        self, cliente, sessao_db, cenario
    ) -> None:
        uma, outra = await _criar(cliente, cenario), await _criar(cliente, cenario, nome="outra")
        rota = f"{_base(cenario['tenant'])}/chaves/{uma['id']}"

        primeira = await cliente.delete(rota, headers=cenario["dono"]["cab"])
        segunda = await cliente.delete(rota, headers=cenario["dono"]["cab"])

        assert primeira.status_code == segunda.status_code == 200
        assert primeira.json()["revogada_em"] and primeira.json() == segunda.json()
        assert await _le(cliente, uma["api_key"]) == 401
        assert await _le(cliente, outra["api_key"]) == 200
        assert await _le(cliente, cenario["tenant"]["cab"]["X-API-Key"]) == 200
        [evento] = await _trilha(sessao_db, "tenant.chave.revogar")
        assert (evento.detalhe["status_anterior"], evento.detalhe["status_novo"]) == (
            "ativa",
            "revogada",
        )

    async def test_vencida_e_conta_ou_consumidor_suspenso_nao_autenticam(
        self, cliente, sessao_db, cenario
    ) -> None:
        chave = await _criar(cliente, cenario)
        id_ = uuid.UUID(cenario["tenant"]["id"])
        await sessao_db.execute(update(ChaveDeTenant).values(expira_em=datetime.now(UTC)))
        await sessao_db.commit()
        assert await _le(cliente, chave["api_key"]) == 401

        await sessao_db.execute(update(ChaveDeTenant).values(expira_em=None))
        await sessao_db.commit()
        assert await _le(cliente, chave["api_key"]) == 200

        await sessao_db.execute(
            update(Tenant).where(Tenant.id == id_).values(status=StatusTenant.SUSPENSO)
        )
        await sessao_db.commit()
        da_principal = await _le(cliente, cenario["tenant"]["cab"]["X-API-Key"])
        assert await _le(cliente, chave["api_key"]) == da_principal != 200

        await sessao_db.execute(
            update(Tenant).where(Tenant.id == id_).values(status=StatusTenant.ATIVO)
        )
        await sessao_db.commit()
        suspenso = await cliente.patch(
            f"/v1/admin/consumidores/{cenario['dono']['id']}",
            json={"status": "suspenso"},
            headers=CAB_ADMIN,
        )
        assert suspenso.status_code == 200
        assert await _le(cliente, chave["api_key"]) == da_principal

    @pytest.mark.parametrize(
        "corpo",
        [
            {"escopos": ["leitura", "producao"]},
            {"escopos": ["chaves"]},
            {"escopos": []},
            {"dias_validade": 0},
            {"extra": 1},
        ],
    )
    async def test_pedido_recusado(self, cliente, cenario, corpo) -> None:
        for rota, cab in (
            (f"{_base(cenario['tenant'])}/chaves", cenario["dono"]["cab"]),
            (f"/v1/admin/tenants/{cenario['tenant']['id']}/chaves", CAB_ADMIN),
        ):
            resposta = await cliente.post(rota, json={**SO_LEITURA, **corpo}, headers=cab)
            assert resposta.status_code == 422, resposta.text

    async def test_escopos_e_prazo_sao_declarados(self, cliente, cenario) -> None:
        for falta in ("escopos", "dias_validade"):
            corpo = {k: v for k, v in SO_LEITURA.items() if k != falta}
            resposta = await cliente.post(
                f"{_base(cenario['tenant'])}/chaves", json=corpo, headers=cenario["dono"]["cab"]
            )
            assert resposta.status_code == 422, falta

    async def test_prazo_nao_passa_do_da_credencial_que_cria(
        self, cliente, sessao_db, cenario
    ) -> None:
        curta = await cliente.post(
            f"/v1/admin/consumidores/{cenario['dono']['id']}/credenciais",
            json={"nome": "curta", "escopos": ["chaves"], "dias_validade": 5},
            headers=CAB_ADMIN,
        )
        cab = _cab(curta.json()["chave"])
        rota = f"{_base(cenario['tenant'])}/chaves"

        longa = await cliente.post(rota, json=SO_LEITURA, headers=cab)
        herdada = await cliente.post(rota, json={**SO_LEITURA, "dias_validade": None}, headers=cab)

        assert longa.status_code == 403 and longa.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert herdada.json()["expira_em"] == curta.json()["expira_em"]
        troca = f"{_base(cenario['tenant'])}/rotacionar-chave"
        assert (
            await cliente.post(troca, json={"dias_validade": 30}, headers=cab)
        ).status_code == 403
        # Atual sem prazo e atual com prazo maior: herdar para no da credencial que pede.
        for atual in (None, datetime.now(UTC) + timedelta(days=40)):
            await sessao_db.execute(update(Tenant).values(api_key_expira_em=atual))
            await sessao_db.commit()
            trocada = await cliente.post(troca, json={}, headers=cab)
            assert trocada.json()["api_key_expira_em"] == curta.json()["expira_em"]

    async def test_lista_mostra_principal_e_adicionais_sem_segredo(self, cliente, cenario) -> None:
        chave = await _criar(cliente, cenario)
        for rota, cab in (
            (f"{_base(cenario['tenant'])}/chaves", cenario["dono"]["cab"]),
            (f"/v1/admin/tenants/{cenario['tenant']['id']}/chaves", CAB_ADMIN),
        ):
            resposta = await cliente.get(rota, headers=cab)
            assert resposta.status_code == 200
            lista = resposta.json()
            assert cenario["tenant"]["cab"]["X-API-Key"].startswith(lista["principal"]["prefixo"])
            assert lista["principal"]["escopos"] == ["leitura", "emissao", "eventos", "recebidos"]
            assert [c["id"] for c in lista["adicionais"]] == [chave["id"]]
            assert chave["api_key"] not in resposta.text and "hash" not in resposta.text

    async def test_a_plataforma_cria_e_revoga_e_tenant_inexistente_e_404(
        self, cliente, cenario
    ) -> None:
        rota = f"/v1/admin/tenants/{cenario['tenant']['id']}/chaves"
        criada = await cliente.post(rota, json=SO_LEITURA, headers=CAB_ADMIN)
        assert criada.status_code == 201 and criada.headers["cache-control"] == "no-store"
        assert await _le(cliente, criada.json()["api_key"]) == 200
        apagada = await cliente.delete(f"{rota}/{criada.json()['id']}", headers=CAB_ADMIN)
        assert apagada.status_code == 200
        assert await _le(cliente, criada.json()["api_key"]) == 401

        nada = f"/v1/admin/tenants/{uuid.uuid4()}/chaves"
        assert (await cliente.get(nada, headers=CAB_ADMIN)).status_code == 404
        assert (await cliente.post(nada, json=SO_LEITURA, headers=CAB_ADMIN)).status_code == 404
        assert (
            await cliente.delete(f"{nada}/{uuid.uuid4()}", headers=CAB_ADMIN)
        ).status_code == 404
        assert (await cliente.get(rota)).status_code == 401, "sem X-Admin-Key"
        assert (await cliente.post(rota, json=SO_LEITURA)).status_code == 401


class TestAlcance:
    async def test_administracao_so_com_escopo_proprio(self, cliente, cenario) -> None:
        """Toda rota do dono, chamada com uma chave adicional que tem todos os escopos possíveis."""
        chave = await _criar(cliente, cenario, escopos=TODOS)
        abertas, fechadas = set(), 0
        for caminho, metodos in aplicacao.openapi()["paths"].items():
            if not any(padrao.match(caminho) for padrao in ROTAS_SO_DO_DONO):
                continue
            for metodo, operacao in metodos.items():
                cabecalhos = {
                    p["name"] for p in operacao.get("parameters", []) if p["in"] == "header"
                }
                if "X-Admin-Key" in cabecalhos or "X-API-Key" not in cabecalhos:
                    continue
                concreto = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), caminho)
                resposta = await cliente.request(
                    metodo.upper(), concreto, headers=_cab(chave["api_key"])
                )
                if resposta.status_code == 403:
                    assert "chave adicional" in resposta.json()["detail"], caminho
                    fechadas += 1
                else:
                    abertas.add(f"{metodo.upper()} {caminho}")
        assert abertas == {
            "GET /v1/me/config-fiscal",
            "PUT /v1/me/config-fiscal",
            "GET /v1/me/webhook",
            "POST /v1/me/webhook",
            "POST /v1/me/webhook/confirmar-rotacao",
            "GET /v1/me/webhook/entregas",
            "POST /v2/webhooks/entregas/{entrega_id}/reprocessar",
        }
        assert fechadas > 20

    @pytest.mark.parametrize(
        ("escopo", "proprias", "alheia"),
        [
            ("webhook", ["/v1/me/webhook", "/v1/me/webhook/entregas"], "/v1/me/config-fiscal"),
            ("cadastro_fiscal", ["/v1/me/config-fiscal"], "/v1/me/webhook"),
        ],
    )
    async def test_cada_escopo_abre_so_as_suas_e_so_quando_pedido(
        self, cliente, cenario, escopo, proprias, alheia
    ) -> None:
        com = await _criar(cliente, cenario, escopos=[escopo])
        sem = await _criar(cliente, cenario, escopos=[e for e in TODOS if e != escopo])
        for rota in proprias:
            assert (await cliente.get(rota, headers=_cab(com["api_key"]))).status_code != 403, rota
            recusada = await cliente.get(rota, headers=_cab(sem["api_key"]))
            assert recusada.status_code == 403, rota
            assert recusada.json()["escopo_exigido"] == escopo
        assert (await cliente.get(alheia, headers=_cab(com["api_key"]))).status_code == 403
        assert await _le(cliente, com["api_key"]) == 403, "administrar não dá leitura de documento"

    async def test_cadastro_fiscal_nao_troca_de_ambiente(self, cliente, cenario) -> None:
        chave = _cab((await _criar(cliente, cenario, escopos=["cadastro_fiscal"]))["api_key"])
        principal = cenario["tenant"]["cab"]
        rota, producao = "/v1/me/config-fiscal", {**CONFIG, "ambiente": "producao"}

        assert (await cliente.put(rota, json=producao, headers=chave)).status_code == 403
        assert (await cliente.get(rota, headers=principal)).json() == [], "nada foi gravado"
        assert (await cliente.put(rota, json=CONFIG, headers=chave)).status_code == 200
        recusada = await cliente.put(rota, json=producao, headers=chave)
        assert recusada.status_code == 403
        assert recusada.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        # A principal continua podendo, e aí o ambiente já é da empresa.
        assert (await cliente.put(rota, json=producao, headers=principal)).status_code == 200
        matriz, filial = (
            {**producao, "cnpj_prestador": cnpj} for cnpj in ("11222333000181", "11222333000262")
        )
        # O cadastro que não diz o prestador não serve: completá-lo escolheria quem emite em produção.
        for pedido in (producao, matriz):
            assert (await cliente.put(rota, json=pedido, headers=chave)).status_code == 403
        assert (await cliente.put(rota, json=matriz, headers=principal)).status_code == 200
        assert (await cliente.put(rota, json=matriz, headers=chave)).status_code == 200
        assert (await cliente.put(rota, json=producao, headers=chave)).status_code == 403

        # Produção em um município não abre em outro, nem para outro prestador; homologação abre.
        outro = {**producao, "municipio_ibge": "3550308", "uf": "SP"}
        assert (await cliente.put(rota, json=outro, headers=chave)).status_code == 403
        homologacao = {**outro, "ambiente": "homologacao"}
        assert (await cliente.put(rota, json=homologacao, headers=chave)).status_code == 200
        assert (await cliente.put(rota, json=outro, headers=chave)).status_code == 403
        com_prestador = {**outro, "cnpj_prestador": "11222333000181"}
        assert (await cliente.put(rota, json=com_prestador, headers=chave)).status_code == 403
        assert (await cliente.put(rota, json=filial, headers=chave)).status_code == 403
        gravados = {
            (c["municipio_ibge"], c["ambiente"], c["cnpj_prestador"])
            for c in (await cliente.get(rota, headers=principal)).json()
        }
        assert gravados == {
            ("5200258", "homologacao", None),
            ("5200258", "producao", "11222333000181"),
            ("3550308", "homologacao", None),
        }

    async def test_cadastro_fiscal_completa_o_prestador_so_fora_de_producao(
        self, cliente, cenario
    ) -> None:
        """Decisão escrita: em homologação o escopo cria e completa. O prestador já dito não é trocado: o outro vira cadastro."""
        chave = _cab((await _criar(cliente, cenario, escopos=["cadastro_fiscal"]))["api_key"])
        rota, matriz, filial = "/v1/me/config-fiscal", "11222333000181", "11222333000262"
        for corpo, esperado in (
            (CONFIG, [None]),
            ({**CONFIG, "cnpj_prestador": matriz}, [matriz]),
            ({**CONFIG, "cnpj_prestador": filial}, [matriz, filial]),
        ):
            assert (await cliente.put(rota, json=corpo, headers=chave)).status_code == 200
            gravados = (await cliente.get(rota, headers=chave)).json()
            assert sorted(str(c["cnpj_prestador"]) for c in gravados) == [str(c) for c in esperado]

    async def test_cadastro_fiscal_nao_troca_o_prestador_em_dois_pedidos(
        self, cliente, cenario
    ) -> None:
        """O pedido sem prestador o apagaria, e o seguinte poria outro no lugar. A chave principal continua podendo."""
        chave = _cab((await _criar(cliente, cenario, escopos=["cadastro_fiscal"]))["api_key"])
        rota, com_prestador = "/v1/me/config-fiscal", {**CONFIG, "cnpj_prestador": "11222333000181"}
        # Sem prestador gravado não há o que apagar: repetir o pedido sem ele continua valendo.
        for corpo in (CONFIG, CONFIG, com_prestador):
            assert (await cliente.put(rota, json=corpo, headers=chave)).status_code == 200
        recusado = await cliente.put(rota, json=CONFIG, headers=chave)
        assert recusado.status_code == 403 and "cnpj_prestador" in recusado.json()["detail"]
        assert (await cliente.put(rota, json=com_prestador, headers=chave)).status_code == 200
        [gravada] = (await cliente.get(rota, headers=chave)).json()
        assert gravada["cnpj_prestador"] == "11222333000181"
        principal = cenario["tenant"]["cab"]
        assert (await cliente.put(rota, json=CONFIG, headers=principal)).status_code == 200

    async def test_cadastro_fiscal_nao_tira_a_empresa_de_producao(self, cliente, cenario) -> None:
        chave = _cab((await _criar(cliente, cenario, escopos=["cadastro_fiscal"]))["api_key"])
        rota, producao = "/v1/me/config-fiscal", {**CONFIG, "ambiente": "producao"}
        principal = cenario["tenant"]["cab"]
        assert (await cliente.put(rota, json=producao, headers=principal)).status_code == 200
        assert (await cliente.put(rota, json=CONFIG, headers=chave)).status_code == 403

    async def test_so_o_dono_com_o_escopo_chaves(self, cliente, sessao_db, cenario) -> None:
        tenant = cenario["tenant"]
        vinculado = await criar_consumidor(cliente, "vinculado", COM_CHAVES)
        alheio = await criar_consumidor(cliente, "alheio", COM_CHAVES)
        vinculo = await vincular(cliente, tenant, vinculado, ["leitura", "emissao"])
        padrao = await criar_consumidor(cliente, "padrao-escopos")
        do_padrao = await criar_tenant(cliente, padrao)
        chave = await _criar(cliente, cenario, escopos=TODOS)

        def pedidos(id_: str) -> list[tuple[str, str, dict | None]]:
            base = f"/v1/consumidor/tenants/{id_}"
            return [
                ("GET", f"{base}/chaves", None),
                ("POST", f"{base}/chaves", SO_LEITURA),
                ("DELETE", f"{base}/chaves/{chave['id']}", None),
                ("POST", f"{base}/rotacionar-chave", {}),
            ]

        antes = (await sessao_db.execute(text("select * from chaves_tenant"))).all()
        nada = str(uuid.uuid4())
        for (metodo, rota, corpo), (_, inexistente, _c) in zip(
            pedidos(tenant["id"]), pedidos(nada), strict=True
        ):
            for quem in (vinculado, alheio):
                resposta = await cliente.request(metodo, rota, json=corpo, headers=quem["cab"])
                controle = await cliente.request(
                    metodo, inexistente, json=corpo, headers=quem["cab"]
                )
                assert resposta.status_code == controle.status_code == 404, rota
                assert resposta.json()["detail"] == controle.json()["detail"]
            for credencial in (tenant["cab"], vinculo["cab"], _cab(chave["api_key"])):
                resposta = await cliente.request(metodo, rota, json=corpo, headers=credencial)
                assert resposta.status_code == 401, "chave de empresa nunca chega à rota"
        for metodo, rota, corpo in pedidos(do_padrao["id"]):
            resposta = await cliente.request(metodo, rota, json=corpo, headers=padrao["cab"])
            assert resposta.status_code == 403, "o escopo `chaves` só existe quando pedido"
            assert resposta.json()["escopo_exigido"] == "chaves"

        await sessao_db.rollback()
        assert (await sessao_db.execute(text("select * from chaves_tenant"))).all() == antes
        assert await _le(cliente, tenant["cab"]["X-API-Key"]) == 200

    async def test_chave_de_outra_empresa_do_mesmo_dono_e_404(self, cliente, cenario) -> None:
        chave = await _criar(cliente, cenario)
        outra = await criar_tenant(cliente, cenario["dono"])
        resposta = await cliente.delete(
            f"{_base(outra)}/chaves/{chave['id']}", headers=cenario["dono"]["cab"]
        )
        assert resposta.status_code == 404
        assert await _le(cliente, chave["api_key"]) == 200

    async def test_nenhuma_chave_em_claro_no_banco_na_trilha_ou_no_log(
        self, cliente, sessao_db, cenario, caplog
    ) -> None:
        caplog.set_level("DEBUG")
        principal = cenario["tenant"]["cab"]["X-API-Key"]
        trocada = (await _trocar(cliente, cenario, sobreposicao_segundos=60)).json()["api_key"]
        adicional = (await _criar(cliente, cenario))["api_key"]
        await _le(cliente, adicional + "x")
        banco = ""
        for tabela in ("tenants", "chaves_tenant", "auditoria_eventos", "criacoes_idempotentes"):
            banco += repr((await sessao_db.execute(text(f"select * from {tabela}"))).all())
        for segredo in (principal, trocada, adicional):
            assert segredo not in banco
            assert segredo not in caplog.text


class TestTrocaPeloDono:
    async def test_troca_na_hora_mesma_conta_mesma_numeracao_e_idempotencia(
        self, cliente, sessao_db, cenario
    ) -> None:
        antiga = cenario["tenant"]["cab"]["X-API-Key"]
        await preparar_emissao_nfse(cliente, _cab(antiga))
        adicional = await _criar(cliente, cenario)
        nota = (await _emite(cliente, antiga)).json()

        resposta = await _trocar(cliente, cenario)

        assert resposta.status_code == 200 and resposta.headers["cache-control"] == "no-store"
        nova = resposta.json()
        assert nova["tenant_id"] == cenario["tenant"]["id"]
        assert nova["api_key_escopos"] == ["leitura", "emissao", "eventos", "recebidos"]
        assert nova["chave_anterior_valida_ate"] is None
        assert await _le(cliente, antiga) == 401
        assert await _le(cliente, adicional["api_key"]) == 200, "a adicional não é da troca"
        repetida = await _emite(cliente, nova["api_key"])
        assert repetida.json()["invoice_id"] == nota["invoice_id"]
        outra = await _emite(cliente, nova["api_key"], "venda-00002")
        assert outra.status_code == 201 and outra.json()["invoice_id"] != nota["invoice_id"]
        [evento] = await _trilha(sessao_db, "tenant.trocar_chave_pelo_dono")
        assert evento.detalhe == {
            "prefixo_anterior": antiga[: len(nova["api_key_prefix"])],
            "prefixo_novo": nova["api_key_prefix"],
            "escopos_anteriores": "leitura, emissao, eventos, recebidos",
            "escopos": "leitura, emissao, eventos, recebidos",
            "expira_em_anterior": "sem prazo",
            "expira_em": "sem prazo",
        }

    async def test_na_sobreposicao_a_anterior_opera_mas_nao_administra_nem_se_renova(
        self, cliente, sessao_db, cenario
    ) -> None:
        antiga = cenario["tenant"]["cab"]["X-API-Key"]
        await preparar_emissao_nfse(cliente, _cab(antiga))
        nova = (await _trocar(cliente, cenario, sobreposicao_segundos=900)).json()

        ate = datetime.fromisoformat(nova["chave_anterior_valida_ate"]) - datetime.now(UTC)
        assert timedelta(seconds=850) < ate <= timedelta(seconds=900)
        assert (await _emite(cliente, antiga)).status_code == 201
        for metodo, rota in (
            ("POST", "/v1/me/rotacionar-chave"),
            ("POST", "/v1/me/vinculos"),
            ("GET", "/v1/me/certificados"),
            ("GET", "/v1/me/webhook"),
        ):
            assert (await cliente.request(metodo, rota, headers=_cab(antiga))).status_code == 403, (
                rota
            )
        assert (await cliente.get("/v1/me", headers=_cab(nova["api_key"]))).status_code == 200
        [evento] = await _trilha(sessao_db, "tenant.trocar_chave_pelo_dono")
        assert evento.detalhe["sobreposicao_ate"]

        await sessao_db.execute(update(ChaveDeTenant).values(expira_em=datetime.now(UTC)))
        await sessao_db.commit()
        assert await _le(cliente, antiga) == 401
        assert await _le(cliente, nova["api_key"]) == 200

    @pytest.mark.parametrize("como", ["revogar", "troca", "propria", "plataforma", "individual"])
    async def test_revogar_ou_trocar_sem_sobreposicao_encerra_tambem_a_anterior(
        self, cliente, cenario, como
    ) -> None:
        primeira = cenario["tenant"]["cab"]["X-API-Key"]
        segunda = (await _trocar(cliente, cenario, sobreposicao_segundos=900)).json()["api_key"]
        terceira = (await _trocar(cliente, cenario, sobreposicao_segundos=900)).json()["api_key"]
        assert [await _le(cliente, c) for c in (primeira, segunda, terceira)] == [200] * 3, (
            "repetir a troca não derruba a que ainda está em uso"
        )
        id_ = cenario["tenant"]["id"]
        if como == "revogar":
            r = await cliente.post(f"/v1/admin/tenants/{id_}/revogar-chave", headers=CAB_ADMIN)
        elif como == "troca":
            r = await _trocar(cliente, cenario)
        elif como == "propria":
            r = await cliente.post("/v1/me/rotacionar-chave", json={}, headers=_cab(terceira))
        elif como == "plataforma":
            r = await cliente.post(
                f"/v1/admin/tenants/{id_}/chave",
                json={"escopos": None, "dias_validade": None},
                headers=CAB_ADMIN,
            )
        else:
            rota = f"{_base(cenario['tenant'])}/chaves"
            lista = (await cliente.get(rota, headers=cenario["dono"]["cab"])).json()["adicionais"]
            assert all(c["principal_anterior"] for c in lista) and len(lista) == 2
            r = await cliente.delete(f"{rota}/{lista[0]['id']}", headers=cenario["dono"]["cab"])
            assert r.status_code == 200
            assert [await _le(cliente, c) for c in (primeira, segunda, terceira)] == [401, 200, 200]
            return
        assert r.status_code in (200, 201), r.text
        assert [await _le(cliente, c) for c in (primeira, segunda, terceira)] == [401] * 3

    async def test_vencida_ou_revogada_volta_pela_troca_e_a_morta_nao_ressuscita(
        self, cliente, sessao_db, cenario
    ) -> None:
        antiga, id_ = cenario["tenant"]["cab"]["X-API-Key"], uuid.UUID(cenario["tenant"]["id"])
        await sessao_db.execute(
            update(Tenant)
            .where(Tenant.id == id_)
            .values(api_key_expira_em=datetime.now(UTC) - timedelta(minutes=1))
        )
        await sessao_db.commit()
        sem_prazo = await _trocar(cliente, cenario)
        assert sem_prazo.status_code == 422, "herdar um prazo vencido devolveria uma chave morta"
        nova = (
            await _trocar(cliente, cenario, dias_validade=None, sobreposicao_segundos=60)
        ).json()
        assert nova["api_key_expira_em"] is None and nova["chave_anterior_valida_ate"] is None
        assert await _le(cliente, antiga) == 401
        assert await _le(cliente, nova["api_key"]) == 200

        await cliente.post(f"/v1/admin/tenants/{id_}/revogar-chave", headers=CAB_ADMIN)
        outra = (await _trocar(cliente, cenario, sobreposicao_segundos=60)).json()
        assert outra["chave_anterior_valida_ate"] is None
        assert await _le(cliente, nova["api_key"]) == 401
        assert await _le(cliente, outra["api_key"]) == 200

    async def test_prazo_herdado_e_sobreposicao_dentro_do_prazo_da_anterior(
        self, cliente, sessao_db, cenario
    ) -> None:
        prazo = datetime.now(UTC) + timedelta(seconds=100)
        await sessao_db.execute(update(Tenant).values(api_key_expira_em=prazo))
        await sessao_db.commit()
        nova = (await _trocar(cliente, cenario, sobreposicao_segundos=900)).json()
        assert datetime.fromisoformat(nova["api_key_expira_em"]) == prazo
        assert datetime.fromisoformat(nova["chave_anterior_valida_ate"]) == prazo
        longa = (await _trocar(cliente, cenario, dias_validade=10)).json()
        assert datetime.fromisoformat(longa["api_key_expira_em"]) > prazo

    async def test_escopos_ampliam_menos_producao(self, cliente, cenario) -> None:
        soleitura = (await _trocar(cliente, cenario, escopos=["leitura"])).json()
        assert soleitura["api_key_escopos"] == ["leitura"]
        pedida = await _trocar(cliente, cenario, escopos=["leitura", "producao"])
        assert pedida.status_code == 403 and pedida.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert await _le(cliente, soleitura["api_key"]) == 200, "a recusa não troca nada"
        ampla = await _trocar(cliente, cenario, escopos=["leitura", "emissao"])
        assert ampla.json()["api_key_escopos"] == ["leitura", "emissao"]

        await cliente.post(
            f"/v1/admin/tenants/{cenario['tenant']['id']}/chave",
            json={"escopos": ["leitura", "producao"], "dias_validade": None},
            headers=CAB_ADMIN,
        )
        mantida = await _trocar(cliente, cenario)
        assert mantida.json()["api_key_escopos"] == ["leitura", "producao"]
        explicita = await _trocar(cliente, cenario, escopos=["producao"])
        assert explicita.json()["api_key_escopos"] == ["producao"]

    async def test_da_chave_antiga_sem_restricao_nao_sai_producao_em_nenhum_passo(
        self, cliente, sessao_db, cenario
    ) -> None:
        antiga = cenario["tenant"]["cab"]["X-API-Key"]
        await sessao_db.execute(update(Tenant).values(api_key_escopos=None))
        await sessao_db.commit()
        nova = (await _trocar(cliente, cenario, sobreposicao_segundos=60)).json()
        assert nova["api_key_escopos"] == ["leitura", "emissao", "eventos", "recebidos"]
        assert nova["producao_retirada"] is True
        propria = await cliente.post(
            "/v1/me/rotacionar-chave",
            json={"escopos": ["leitura", "emissao", "producao"]},
            headers=_cab(nova["api_key"]),
        )
        assert propria.status_code == 403 and propria.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        # A anterior, sem restrição, ainda vale na sobreposição, mas também não troca a chave da empresa.
        assert await _le(cliente, antiga) == 200
        pela_antiga = await cliente.post(
            "/v1/me/rotacionar-chave", json={"escopos": ["producao"]}, headers=_cab(antiga)
        )
        assert pela_antiga.status_code == 403
        assert await _le(cliente, nova["api_key"]) == 200, "nada foi trocado"
        assert (await cliente.get("/v1/me/webhook", headers=_cab(antiga))).status_code == 403
        recusada = await _trocar(cliente, cenario, escopos=["producao"])
        assert recusada.status_code == 403, "sem restrição não é ter `producao`"

    async def test_chave_sem_nenhum_escopo_continua_sem_nenhum(
        self, cliente, sessao_db, cenario
    ) -> None:
        await sessao_db.execute(update(Tenant).values(api_key_escopos=[]))
        await sessao_db.commit()
        nova = (await _trocar(cliente, cenario)).json()
        assert nova["api_key_escopos"] == [] and nova["producao_retirada"] is False

    @pytest.mark.parametrize("escopos", [None, ["leitura", "producao"]])
    @pytest.mark.parametrize("situacao", ["vencida", "revogada"])
    async def test_producao_vencida_ou_revogada_nao_volta(
        self, cliente, sessao_db, cenario, situacao, escopos
    ) -> None:
        await _da_plataforma(cliente, cenario, ["leitura", "producao"], 1)
        if situacao == "vencida":
            await sessao_db.execute(
                update(Tenant).values(api_key_expira_em=datetime.now(UTC) - timedelta(days=3))
            )
            await sessao_db.commit()
        else:
            await _revogar_acesso(cliente, cenario)
        corpo = {"escopos": escopos} if escopos else {}
        nova = (await _trocar(cliente, cenario, dias_validade=None, **corpo)).json()
        assert nova["api_key_escopos"] == ["leitura"] and nova["producao_retirada"] is True
        # Nem no passo seguinte: já não há de onde tirar.
        de_novo = await _trocar(cliente, cenario, escopos=["leitura", "producao"])
        assert de_novo.status_code == 403
        propria = await cliente.post(
            "/v1/me/rotacionar-chave",
            json={"escopos": ["leitura", "producao"]},
            headers=_cab(nova["api_key"]),
        )
        assert propria.status_code == 403

    async def test_producao_em_vigor_passa_adiante_com_o_mesmo_vencimento(
        self, cliente, cenario
    ) -> None:
        dada = await _da_plataforma(cliente, cenario, ["leitura", "producao"], 10)
        for corpo in ({}, {"dias_validade": None}, {"escopos": ["leitura", "producao"]}):
            nova = (await _trocar(cliente, cenario, **corpo)).json()
            assert nova["api_key_escopos"] == ["leitura", "producao"], corpo
            assert nova["api_key_expira_em"] == dada["api_key_expira_em"], corpo
            assert nova["producao_retirada"] is False
        maior = await _trocar(cliente, cenario, dias_validade=11)
        assert maior.status_code == 403
        assert await _le(cliente, nova["api_key"]) == 200, "a recusa não troca nada"
        menor = (await _trocar(cliente, cenario, dias_validade=2)).json()
        assert menor["api_key_expira_em"] < dada["api_key_expira_em"]
        assert "producao" in menor["api_key_escopos"]
        # Sem `producao`, o prazo volta a ser do dono.
        livre = (await _trocar(cliente, cenario, escopos=["leitura"], dias_validade=None)).json()
        assert livre["api_key_expira_em"] is None and livre["producao_retirada"] is True

    @pytest.mark.parametrize("segundos", [-1, 901])
    async def test_teto_da_sobreposicao(self, cliente, cenario, segundos) -> None:
        assert (await _trocar(cliente, cenario, sobreposicao_segundos=segundos)).status_code == 422


class TestRevogacaoDoAcesso:
    """`POST /v1/admin/tenants/{id}/revogar-chave`: nenhuma chave da empresa sobra, e o vínculo que sobra é dito."""

    async def test_caem_todas_as_chaves_e_o_vinculo_ativo_e_listado(
        self, cliente, sessao_db, cenario
    ) -> None:
        parceiro = await criar_consumidor(cliente, "parceiro")
        vinculo = await vincular(cliente, cenario["tenant"], parceiro, ["leitura"])
        encerrado = await criar_consumidor(cliente, "encerrado")
        antigo = await vincular(cliente, cenario["tenant"], encerrado, ["leitura"])
        await cliente.delete(f"/v1/me/vinculos/{antigo['id']}", headers=cenario["tenant"]["cab"])
        adicionais = [await _criar(cliente, cenario, escopos=TODOS) for _ in range(2)]
        anterior = cenario["tenant"]["cab"]["X-API-Key"]
        atual = (await _trocar(cliente, cenario, sobreposicao_segundos=900)).json()["api_key"]
        todas = [anterior, atual, *(c["api_key"] for c in adicionais)]
        do_vinculo = vinculo["cab"]["X-API-Key"]
        vizinha = await criar_tenant(cliente, cenario["dono"])
        da_vizinha = await _criar(cliente, {**cenario, "tenant": vizinha})

        feito = await _revogar_acesso(cliente, cenario)

        assert [await _le(cliente, c) for c in todas] == [401] * 4
        assert feito["chaves_encerradas"] == 3 and feito["vinculos_encerrados"] == []
        [ativo] = feito["vinculos_ativos"]
        assert (ativo["id"], ativo["consumidor"]) == (vinculo["id"], "parceiro")
        assert await _le(cliente, do_vinculo) == 200
        assert await _le(cliente, da_vizinha["api_key"]) == 200, "só a empresa pedida"
        assert len(await _trilha(sessao_db, "tenant.chave.revogar")) == 3
        assert not [c for c in todas if c in str(feito)]

        feito = await _revogar_acesso(cliente, cenario, encerrar_vinculos=True)

        assert feito["chaves_encerradas"] == 0 and feito["vinculos_ativos"] == []
        assert [v["id"] for v in feito["vinculos_encerrados"]] == [vinculo["id"]]
        assert feito["vinculos_encerrados"][0]["revogado_em"]
        assert await _le(cliente, do_vinculo) == 401
        assert (await _trilha(sessao_db, "vinculo.revogar"))[-1].ator == "admin"
        emitir = f"/v1/consumidor/vinculos/{vinculo['id']}/credencial"
        assert (await cliente.post(emitir, headers=parceiro["cab"])).status_code == 404


class TestTeto:
    async def test_adicionais_em_vigor(self, cliente, cenario, teto) -> None:
        teto(2)
        rota = f"{_base(cenario['tenant'])}/chaves"
        uma, _outra = await _criar(cliente, cenario), await _criar(cliente, cenario)
        for caminho, cab in (
            (rota, cenario["dono"]["cab"]),
            (f"/v1/admin/tenants/{cenario['tenant']['id']}/chaves", CAB_ADMIN),
        ):
            cheia = await cliente.post(caminho, json=SO_LEITURA, headers=cab)
            assert cheia.status_code == 409 and cheia.json()["codigo"] == "CHAVES_LIMITE"
            assert "2" in cheia.json()["detail"]
        # A troca com sobreposição não ocupa a vaga de adicional; revogar abre vaga.
        assert (await _trocar(cliente, cenario, sobreposicao_segundos=60)).status_code == 200
        await cliente.delete(f"{rota}/{uma['id']}", headers=cenario["dono"]["cab"])
        await _criar(cliente, cenario)

    async def test_anteriores_em_sobreposicao(self, cliente, cenario, teto) -> None:
        teto(1)
        primeira = await _trocar(cliente, cenario, sobreposicao_segundos=60)
        cheia = await _trocar(cliente, cenario, sobreposicao_segundos=60)
        assert cheia.status_code == 409 and cheia.json()["codigo"] == "CHAVES_LIMITE"
        assert "sobreposição" in cheia.json()["detail"]
        assert await _le(cliente, primeira.json()["api_key"]) == 200, "a recusa não troca nada"
        assert (await _trocar(cliente, cenario)).status_code == 200


class TestOrdemDasTravas:
    """Empresa, depois chaves e vínculos, depois a trilha: a revogação do acesso nunca é a desfeita por um impasse."""

    @pytest.fixture
    async def com_vinculos(self, cliente, cenario) -> dict[str, Any]:
        vinculos = []
        for nome in ("parceiro", "outro-parceiro"):
            consumidor = await criar_consumidor(cliente, nome)
            vinculo = await vincular(cliente, cenario["tenant"], consumidor, ["leitura"])
            vinculos.append({**vinculo, "consumidor": consumidor})
        return {**cenario, "vinculos": vinculos}

    async def _pelo_vinculo(self, sessao, cenario: dict, o_que: str) -> None:
        from app.consumidores import service

        vinculo = cenario["vinculos"][0]
        if o_que == "emitir":
            await service.emitir_credencial_de_vinculo(
                sessao,
                uuid.UUID(vinculo["consumidor"]["id"]),
                uuid.UUID(vinculo["id"]),
                reconferir=ja_conferida,
            )
        else:
            await service.revogar_vinculo(
                sessao, uuid.UUID(cenario["tenant"]["id"]), uuid.UUID(vinculo["id"])
            )

    async def _registrar(self, sessao, cenario: dict) -> None:
        await auditoria.registrar(
            sessao,
            acao="vinculo.teste",
            recurso_tipo="vinculo_consumidor",
            tenant_id=uuid.UUID(cenario["tenant"]["id"]),
            ator="teste",
        )

    @pytest.mark.parametrize("encerrar", [True, False])
    @pytest.mark.parametrize("o_que", ["emitir", "revogar"])
    async def test_o_vinculo_chega_primeiro(self, com_vinculos, o_que, encerrar) -> None:
        from app.consumidores import service

        id_ = uuid.UUID(com_vinculos["tenant"]["id"])
        fabrica = obter_sessionmaker()
        async with fabrica() as do_vinculo, fabrica() as da_revogacao:
            await self._pelo_vinculo(do_vinculo, com_vinculos, o_que)
            revogar = asyncio.create_task(
                service.revogar_acesso(da_revogacao, id_, ator="teste", encerrar_vinculos=encerrar)
            )
            await asyncio.sleep(0.4)
            assert not revogar.done(), "a revogação espera"
            await self._registrar(do_vinculo, com_vinculos)
            await do_vinculo.commit()
            feito = await revogar
            await da_revogacao.commit()
        assert len(feito.vinculos) == (2 if o_que == "emitir" else 1)

    @pytest.mark.parametrize("o_que", ["emitir", "revogar"])
    async def test_a_revogacao_chega_primeiro(self, cliente, com_vinculos, o_que) -> None:
        from app.consumidores import service

        id_ = uuid.UUID(com_vinculos["tenant"]["id"])
        fabrica = obter_sessionmaker()
        async with fabrica() as do_vinculo, fabrica() as da_revogacao:
            await service.revogar_acesso(da_revogacao, id_, ator="teste", encerrar_vinculos=True)
            outra = asyncio.create_task(self._pelo_vinculo(do_vinculo, com_vinculos, o_que))
            await asyncio.sleep(0.4)
            assert not outra.done(), "espera a revogação"
            await da_revogacao.commit()
            if o_que == "emitir":
                with pytest.raises(service.RecursoNaoEncontrado):
                    await outra
            else:
                await outra
            await do_vinculo.commit()
        assert [await _le(cliente, v["cab"]["X-API-Key"]) for v in com_vinculos["vinculos"]] == [
            401,
            401,
        ]

    async def test_quem_ja_segura_a_trilha_nao_derruba_a_revogacao(self, com_vinculos) -> None:
        """Qualquer operação da empresa registra na trilha: a cabeça travada e o evento ainda por gravar."""
        from app.consumidores import service
        from app.core import auditoria_cadeia

        id_ = uuid.UUID(com_vinculos["tenant"]["id"])
        fabrica = obter_sessionmaker()
        async with fabrica() as da_operacao, fabrica() as da_revogacao:
            evento = AuditoriaEvento(
                tenant_id=id_, acao="vinculo.teste", recurso_tipo="tenant", ator="teste"
            )
            await auditoria_cadeia.encadear(da_operacao, evento)
            revogar = asyncio.create_task(
                service.revogar_acesso(da_revogacao, id_, ator="teste", encerrar_vinculos=True)
            )
            await asyncio.sleep(0.4)
            da_operacao.add(evento)
            await da_operacao.commit()
            await revogar
            await da_revogacao.commit()

    async def test_quem_muda_a_empresa_e_audita_nao_cruza_com_a_revogacao(
        self, cliente, sessao_db, cenario
    ) -> None:
        """A mudança da empresa vai ao banco antes da cabeça da trilha, mesmo quando quem muda não a grava antes de auditar."""
        uma = await _criar(cliente, cenario)
        id_ = uuid.UUID(cenario["tenant"]["id"])
        async with obter_sessionmaker()() as da_revogacao:
            await travar_empresa(da_revogacao, id_)
            habilitar = asyncio.create_task(
                cliente.put(
                    f"/v1/admin/tenants/{id_}/producao",
                    json={"modelos": ["nfe"]},
                    headers=CAB_ADMIN,
                )
            )
            await asyncio.sleep(0.5)
            assert not habilitar.done(), "espera a revogação"
            await servico.revogar(da_revogacao, id_, uuid.UUID(uma["id"]), ator="teste")
            await da_revogacao.commit()
        assert (await habilitar).status_code == 200
        assert await _le(cliente, uma["api_key"]) == 401

    @pytest.mark.parametrize(("encerrar", "rodadas"), [(True, 25), (False, 20)])
    async def test_volume_sem_nenhuma_falha(self, cliente, com_vinculos, encerrar, rodadas) -> None:
        """Pela aplicação: emissões de credencial (e, encerrando, a revogação de um vínculo) ao mesmo tempo que a revogação."""
        principal = com_vinculos["tenant"]["cab"]["X-API-Key"]
        for rodada in range(rodadas):
            adicional = (await _criar(cliente, com_vinculos))["api_key"]
            um, outro = com_vinculos["vinculos"]
            pedidos = [
                cliente.post(
                    f"/v1/consumidor/vinculos/{um['id']}/credencial",
                    headers=um["consumidor"]["cab"],
                )
                for _ in range(3 if encerrar else 2)
            ]
            if encerrar:
                pedidos.append(
                    cliente.delete(f"/v1/me/vinculos/{outro['id']}", headers=_cab(principal))
                )
            feito, *demais = await asyncio.gather(
                _revogar_acesso(cliente, com_vinculos, encerrar_vinculos=encerrar), *pedidos
            )
            assert {r.status_code for r in demais} <= {200, 401, 404}, rodada
            assert [await _le(cliente, c) for c in (principal, adicional)] == [401, 401], rodada
            assert len(feito["vinculos_ativos"]) == (0 if encerrar else 2)
            principal = (await _trocar(cliente, com_vinculos)).json()["api_key"]
            if encerrar:
                da_vez = {**com_vinculos["tenant"], "cab": _cab(principal)}
                com_vinculos["vinculos"] = [
                    {
                        **await vincular(cliente, da_vez, v["consumidor"], ["leitura"]),
                        "consumidor": v["consumidor"],
                    }
                    for v in (um, outro)
                ]


class TestCorrida:
    """Conexões reais: cada requisição tem a própria sessão no PostgreSQL."""

    async def test_trocas_simultaneas_deixam_uma_chave_so(self, cliente, cenario) -> None:
        respostas = await asyncio.gather(*(_trocar(cliente, cenario) for _ in range(6)))
        assert [r.status_code for r in respostas] == [200] * 6
        valem = [await _le(cliente, r.json()["api_key"]) for r in respostas]
        assert sorted(valem) == [200] + [401] * 5
        assert await _le(cliente, cenario["tenant"]["cab"]["X-API-Key"]) == 401

    async def test_revogacao_durante_a_troca_nao_deixa_a_anterior_viva(
        self, cliente, cenario
    ) -> None:
        """A troca com sobreposição ainda não gravou quando a revogação chega: ela espera e encerra as duas."""
        from app.tenants import service

        id_ = uuid.UUID(cenario["tenant"]["id"])
        fabrica = obter_sessionmaker()
        async with fabrica() as da_troca, fabrica() as da_revogacao:
            feita = await service.trocar_pelo_dono(
                da_troca,
                id_,
                service.TrocaPeloDono(None, None, True, 900),
                ator="teste",
                expira_da_credencial=None,
            )
            revogar = asyncio.create_task(service.revogar_chaves(da_revogacao, id_, ator="teste"))
            await asyncio.sleep(0.3)
            assert not revogar.done(), "a revogação espera a troca"
            await da_troca.commit()
            await revogar
            await da_revogacao.commit()
        assert await _le(cliente, feita.chave) == 401
        assert await _le(cliente, cenario["tenant"]["cab"]["X-API-Key"]) == 401

    @pytest.mark.parametrize("o_que", ["chave", "vinculo"])
    async def test_credencial_pedida_durante_a_revogacao_nao_sobra(
        self, cliente, cenario, o_que
    ) -> None:
        """A revogação chega primeiro e ainda não gravou. O vínculo pedido com a principal é recusado, e a chave pedida pelo dono
        também: quem pediu antes de o corte ser confirmado cai com ele."""
        from app.consumidores import service

        await criar_consumidor(cliente, "parceiro")
        id_ = uuid.UUID(cenario["tenant"]["id"])
        async with obter_sessionmaker()() as da_revogacao:
            await service.revogar_acesso(da_revogacao, id_, ator="teste", encerrar_vinculos=True)
            if o_que == "chave":
                pedido = asyncio.create_task(
                    cliente.post(
                        f"{_base(cenario['tenant'])}/chaves",
                        json=SO_LEITURA,
                        headers=cenario["dono"]["cab"],
                    )
                )
            else:
                pedido = asyncio.create_task(
                    cliente.post(
                        "/v1/me/vinculos",
                        json={"consumidor": "parceiro", "escopos": ["leitura"]},
                        headers=cenario["tenant"]["cab"],
                    )
                )
            await asyncio.sleep(0.5)
            assert not pedido.done(), "espera a revogação"
            await da_revogacao.commit()
        if o_que == "chave":
            assert (await pedido).status_code == 409
        else:
            assert (await pedido).status_code == 401
            nova = (await _trocar(cliente, cenario)).json()["api_key"]
            assert (await cliente.get("/v1/me/vinculos", headers=_cab(nova))).json() == []

    async def test_o_teto_vale_para_criacoes_simultaneas(self, cliente, cenario, teto) -> None:
        teto(2)
        rota = f"{_base(cenario['tenant'])}/chaves"
        respostas = await asyncio.gather(
            *(cliente.post(rota, json=SO_LEITURA, headers=cenario["dono"]["cab"]) for _ in range(6))
        )
        assert sorted(r.status_code for r in respostas) == [201] * 2 + [409] * 4

    async def test_revogar_a_anterior_durante_a_troca_nao_trava(self, cliente, cenario) -> None:
        await _trocar(cliente, cenario, sobreposicao_segundos=900)
        rota = f"{_base(cenario['tenant'])}/chaves"
        [anterior] = (await cliente.get(rota, headers=cenario["dono"]["cab"])).json()["adicionais"]
        for _ in range(3):
            respostas = await asyncio.gather(
                _trocar(cliente, cenario, sobreposicao_segundos=0),
                cliente.delete(f"{rota}/{anterior['id']}", headers=cenario["dono"]["cab"]),
                _trocar(cliente, cenario, sobreposicao_segundos=900),
            )
            assert [r.status_code for r in respostas] == [200] * 3

    async def test_uso_durante_a_troca_nunca_ve_a_conta_sem_chave(self, cliente, cenario) -> None:
        """Com sobreposição, a chave em uso atravessa a troca sem uma recusa sequer."""
        antiga = cenario["tenant"]["cab"]["X-API-Key"]
        codigos: list[int] = []

        async def usar() -> None:
            for _ in range(15):
                codigos.append(await _le(cliente, antiga))

        await asyncio.gather(
            usar(), usar(), _trocar(cliente, cenario, sobreposicao_segundos=900), usar()
        )
        assert set(codigos) == {200} and len(codigos) == 45

    async def test_emissao_em_voo_termina_depois_da_troca(
        self, cliente, cenario, monkeypatch
    ) -> None:
        from app.nfse.adapter import SefinMockAdapter

        antiga = cenario["tenant"]["cab"]["X-API-Key"]
        await preparar_emissao_nfse(cliente, _cab(antiga))
        em_voo, seguir = threading.Event(), threading.Event()
        original = SefinMockAdapter.emitir

        def devagar(self: Any, dps: bytes) -> Any:
            em_voo.set()
            assert seguir.wait(30)
            return original(self, dps)

        monkeypatch.setattr(SefinMockAdapter, "emitir", devagar)
        emissao = asyncio.create_task(_emite(cliente, antiga))
        assert await asyncio.to_thread(em_voo.wait, 20)
        nova = await asyncio.wait_for(_trocar(cliente, cenario), 20)
        assert nova.status_code == 200 and await _le(cliente, antiga) == 401
        seguir.set()
        nota = await emissao
        assert nota.status_code == 201, nota.text
        repetida = await _emite(cliente, nova.json()["api_key"])
        assert repetida.json()["invoice_id"] == nota.json()["invoice_id"]


class TestContingenciaSemChaveNaMao:
    """O worker transmite pela empresa: basta uma chave em vigor com `emissao`."""

    async def test_vale_a_principal_ou_uma_adicional_em_vigor(
        self, cliente, sessao_db, cenario
    ) -> None:
        async def conferir() -> None:
            sessao_db.expire_all()
            tenant = await sessao_db.get_one(Tenant, uuid.UUID(cenario["tenant"]["id"]))
            await servico.exigir_emissao_da_empresa(sessao_db, tenant)

        await conferir()
        await _trocar(cliente, cenario, escopos=["leitura"])
        await _criar(cliente, cenario)
        with pytest.raises(ErroDeCliente) as recusa:
            await conferir()
        assert recusa.value.codigo is CodigoErro.ESCOPO_INSUFICIENTE

        emissora = await _criar(cliente, cenario, escopos=["emissao"])
        await conferir()
        await sessao_db.execute(
            update(ChaveDeTenant)
            .where(ChaveDeTenant.id == uuid.UUID(emissora["id"]))
            .values(expira_em=datetime.now(UTC))
        )
        with pytest.raises(ErroDeCliente):
            await conferir()
        await sessao_db.rollback()
        await cliente.delete(
            f"{_base(cenario['tenant'])}/chaves/{emissora['id']}", headers=cenario["dono"]["cab"]
        )
        with pytest.raises(ErroDeCliente):
            await conferir()
