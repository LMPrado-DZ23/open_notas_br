"""Escopos por chave de API (§75).

Antes: a chave era tudo-ou-nada no tenant. Não havia como dar só leitura ao ERP e só emissão ao PDV,
que é o caso real de integração.

Regra aplicada: `GET`/`HEAD`/`OPTIONS` exigem `leitura`; o resto exige `emissao`.
**Sem escopo (`None`) = sem restrição** — é o que mantém chave antiga funcionando.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime
from typing import Any

import pytest
from app.core.security import hash_api_key
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.tenants import service as tenant_service
from sqlalchemy import select

from tests.test_fase2_certificado import SENHA, gerar_pfx


def cabecalho(chave: str) -> dict[str, str]:
    return {"X-API-Key": chave}


async def _preparar(cliente, slug: str) -> dict[str, Any]:
    criado = await cliente.post("/v1/tenants", json={"slug": slug, "nome": f"{slug} LTDA"})
    assert criado.status_code == 201, criado.text
    tenant = criado.json()
    await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "simples_nacional": True,
            "regime_tributario": 1,
            "municipio_ibge": "3550308",
            "uf": "SP",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010701",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
        },
        headers=cabecalho(tenant["api_key"]),
    )
    # Emissão exige A1 ativo; o cenário de escopo precisa de uma emissão que PASSE para provar o
    # contrário (barrada por escopo, não por falta de certificado).
    certificado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cabecalho(tenant["api_key"]),
    )
    assert certificado.status_code == 201, certificado.text
    return tenant


async def _rotacionar(cliente, chave: str, **corpo) -> dict[str, Any]:
    resposta = await cliente.post("/v1/me/rotacionar-chave", json=corpo, headers=cabecalho(chave))
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


class TestCompatibilidade:
    async def test_chave_sem_escopo_continua_com_tudo(self, cliente) -> None:
        """A ausência de escopo não pode virar ausência de acesso."""
        tenant = await _preparar(cliente, "esc-compat")

        leitura = await cliente.get("/v1/me", headers=cabecalho(tenant["api_key"]))
        escrita = await cliente.put(
            "/v1/me/config-fiscal",
            json={
                "simples_nacional": True,
                "regime_tributario": 1,
                "municipio_ibge": "3550308",
                "uf": "SP",
                "ambiente": "homologacao",
                "codigo_tributacao_nacional": "010701",
                "serie_dps": "1",
                "aliquota_iss": 0.05,
            },
            headers=cabecalho(tenant["api_key"]),
        )

        assert leitura.status_code == 200
        assert escrita.status_code == 200
        assert leitura.status_code == 200


class TestEscopoDeLeitura:
    async def test_leitura_passa_emissao_e_barrada(self, cliente) -> None:
        tenant = await _preparar(cliente, "esc-leitura")
        nova = await _rotacionar(cliente, tenant["api_key"], escopos=["leitura"])
        chave = nova["api_key"]

        assert nova["api_key_escopos"] == ["leitura"]

        leitura = await cliente.get("/v1/me", headers=cabecalho(chave))
        escrita = await cliente.post(
            "/v1/emissoes",
            json={"idempotency_key": "esc-0001", "valor": "10.00", "descricao": "Servico"},
            headers=cabecalho(chave),
        )

        assert leitura.status_code == 200
        assert escrita.status_code == 403
        assert "emissao" in escrita.json()["detail"]

    async def test_a_chave_anterior_deixa_de_valer(self, cliente) -> None:
        tenant = await _preparar(cliente, "esc-antiga")
        await _rotacionar(cliente, tenant["api_key"], escopos=["leitura"])

        antiga = await cliente.get("/v1/me", headers=cabecalho(tenant["api_key"]))

        assert antiga.status_code == 401


class TestEscopoDeEmissao:
    async def test_emissao_passa_leitura_e_barra(self, cliente) -> None:
        tenant = await _preparar(cliente, "esc-emissao")
        nova = await _rotacionar(cliente, tenant["api_key"], escopos=["emissao"])
        chave = nova["api_key"]

        emissao = await cliente.post(
            "/v1/emissoes",
            json={"idempotency_key": "esc-0002", "valor": "10.00", "descricao": "Servico"},
            headers=cabecalho(chave),
        )
        leitura = await cliente.get("/v1/me", headers=cabecalho(chave))

        assert emissao.status_code == 201, emissao.text
        assert leitura.status_code == 403
        assert "leitura" in leitura.json()["detail"]


class TestRotacaoNaoAmplia:
    """A chave só emite, para si mesma, uma chave que pode o mesmo ou menos (a regra do consumidor, ADR 0015)."""

    async def test_escopo_a_mais_e_recusado_e_a_chave_atual_continua(
        self, cliente, sessao_db
    ) -> None:
        tenant = await _preparar(cliente, "amplia-escopo")
        chave = (await _rotacionar(cliente, tenant["api_key"], escopos=["leitura", "emissao"]))[
            "api_key"
        ]

        recusada = await cliente.post(
            "/v1/me/rotacionar-chave",
            json={"escopos": ["leitura", "producao", "eventos"]},
            headers=cabecalho(chave),
        )

        assert recusada.status_code == 403, recusada.text
        corpo = recusada.json()
        assert corpo["codigo"] == "ESCOPO_INSUFICIENTE"
        assert "eventos, producao" in corpo["detail"]
        assert (await cliente.get("/v1/me", headers=cabecalho(chave))).status_code == 200
        assert len(await _rotacoes(sessao_db)) == 1, "a recusa não registra rotação"

    @pytest.mark.parametrize("corpo", [None, {}, {"escopos": None, "dias_validade": None}])
    async def test_o_que_nao_e_pedido_e_herdado(self, cliente, corpo) -> None:
        tenant = await _preparar(cliente, "herda")
        atual = await _rotacionar(
            cliente, tenant["api_key"], dias_validade=30, escopos=["leitura", "emissao"]
        )

        nova = await cliente.post(
            "/v1/me/rotacionar-chave", json=corpo, headers=cabecalho(atual["api_key"])
        )

        assert nova.status_code == 200, nova.text
        assert nova.json()["api_key"] != atual["api_key"]
        for campo in ("api_key_escopos", "api_key_expira_em"):
            assert nova.json()[campo] == atual[campo], campo

    async def test_prazo_maior_e_recusado_e_menor_passa(self, cliente) -> None:
        tenant = await _preparar(cliente, "amplia-prazo")
        atual = await _rotacionar(cliente, tenant["api_key"], dias_validade=30)

        recusada = await cliente.post(
            "/v1/me/rotacionar-chave",
            json={"dias_validade": 31},
            headers=cabecalho(atual["api_key"]),
        )
        assert recusada.status_code == 403, recusada.text
        assert recusada.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert "tempo" in recusada.json()["detail"]

        menor = await _rotacionar(cliente, atual["api_key"], dias_validade=29)
        assert menor["api_key_expira_em"] < atual["api_key_expira_em"]
        assert menor["api_key_escopos"] is None

    async def test_restringir_e_nenhum_escopo_continuam_valendo(self, cliente) -> None:
        tenant = await _preparar(cliente, "restringe")
        chave = (await _rotacionar(cliente, tenant["api_key"], escopos=["leitura", "emissao"]))[
            "api_key"
        ]

        assert (await _rotacionar(cliente, chave, escopos=[]))["api_key_escopos"] == []

    async def test_chave_sem_escopos_declarados_nao_se_da_producao(
        self, cliente, sessao_db
    ) -> None:
        """Conceder `producao` é ato da plataforma. Os demais escopos, e a herança sem pedido, seguem como sempre."""
        tenant = await _preparar(cliente, "sem-restricao")

        recusada = await cliente.post(
            "/v1/me/rotacionar-chave",
            json={"escopos": ["emissao", "producao"]},
            headers=cabecalho(tenant["api_key"]),
        )

        assert recusada.status_code == 403, recusada.text
        corpo = recusada.json()
        assert corpo["codigo"] == "ESCOPO_INSUFICIENTE"
        assert corpo["escopos_a_mais"] == ["producao"]
        assert await _rotacoes(sessao_db) == [], "a recusa não registra rotação"
        herdada = await _rotacionar(cliente, tenant["api_key"])
        assert herdada["api_key_escopos"] is None
        demais = ["leitura", "emissao", "eventos", "recebidos"]
        nova = await _rotacionar(cliente, herdada["api_key"], escopos=demais)
        assert nova["api_key_escopos"] == demais

    async def test_chave_revogada_durante_a_rotacao_continua_revogada(
        self, cliente, sessao_db, monkeypatch
    ) -> None:
        """A revogação entra depois da autenticação e antes da trava: a rotação não pode desfazê-la."""
        tenant = await _preparar(cliente, "revoga-corrida")
        original = tenant_service.rotacionar_pela_chave

        async def com_revogacao_no_meio(sessao, registro, **pedido):
            await tenant_service.revogar_chaves(sessao_db, registro.id, ator="admin")
            await sessao_db.commit()
            return await original(sessao, registro, **pedido)

        monkeypatch.setattr(tenant_service, "rotacionar_pela_chave", com_revogacao_no_meio)
        resposta = await cliente.post(
            "/v1/me/rotacionar-chave", headers=cabecalho(tenant["api_key"])
        )

        assert resposta.status_code == 401, resposta.text
        assert "api_key" not in resposta.json()
        registro = await sessao_db.get(Tenant, uuid.UUID(tenant["id"]), populate_existing=True)
        assert registro.api_key_revogada_em is not None

    async def test_a_linha_esta_travada_entre_a_conferencia_e_a_troca(
        self, cliente, monkeypatch
    ) -> None:
        tenant = await _preparar(cliente, "trava-rotacao")
        original = tenant_service.rotacionar_chave
        travada: list[bool] = []

        async def espia(sessao, tenant_id, **pedido):
            async with obter_sessionmaker()() as outra:
                livre = await outra.scalar(
                    select(Tenant.id)
                    .where(Tenant.id == tenant_id)
                    .with_for_update(skip_locked=True)
                )
            travada.append(livre is None)
            return await original(sessao, tenant_id, **pedido)

        monkeypatch.setattr(tenant_service, "rotacionar_chave", espia)
        await _rotacionar(cliente, tenant["api_key"])

        assert travada == [True]

    async def test_duas_rotacoes_da_mesma_chave_so_uma_vale(self, cliente) -> None:
        tenant = await _preparar(cliente, "duas-rotacoes")

        respostas = await asyncio.gather(
            *(
                cliente.post("/v1/me/rotacionar-chave", headers=cabecalho(tenant["api_key"]))
                for _ in range(2)
            )
        )

        assert sorted(r.status_code for r in respostas) == [200, 401]
        [valida] = [r.json()["api_key"] for r in respostas if r.status_code == 200]
        assert (await cliente.get("/v1/me", headers=cabecalho(valida))).status_code == 200


async def _rotacoes(sessao_db) -> list[AuditoriaEvento]:
    return list(
        await sessao_db.scalars(
            select(AuditoriaEvento)
            .where(AuditoriaEvento.acao == "tenant.rotacionar_chave")
            .order_by(AuditoriaEvento.criado_em)
        )
    )


class TestRotacaoNaTrilha:
    async def test_prefixos_escopos_prazo_e_autor_sem_a_chave(self, cliente, sessao_db) -> None:
        tenant = await _preparar(cliente, "trilha-rotacao")
        await _preparar(cliente, "trilha-vizinho")
        primeira = await _rotacionar(
            cliente, tenant["api_key"], dias_validade=30, escopos=["leitura", "emissao"]
        )
        ampla = await _preparar(cliente, "trilha-ampla")
        segunda = await _rotacionar(cliente, ampla["api_key"])

        limitada, sem_limite = await _rotacoes(sessao_db)

        assert str(limitada.tenant_id) == tenant["id"]
        assert limitada.ator == tenant["api_key_prefix"]
        assert limitada.detalhe == {
            "prefixo_anterior": tenant["api_key_prefix"],
            "prefixo_novo": primeira["api_key_prefix"],
            "escopos_anteriores": "sem restrição",
            "escopos": "leitura, emissao",
            "expira_em_anterior": "sem prazo",
            "expira_em": datetime.fromisoformat(primeira["api_key_expira_em"]).isoformat(),
        }
        assert str(sem_limite.tenant_id) == ampla["id"]
        assert sem_limite.detalhe["escopos"] == "sem restrição"
        assert sem_limite.detalhe["expira_em"] == "sem prazo"
        gravado = f"{limitada.detalhe} {limitada.ator} {sem_limite.detalhe} {sem_limite.ator}"
        for chave in (tenant["api_key"], primeira["api_key"], segunda["api_key"]):
            assert chave not in gravado
            assert hash_api_key(chave) not in gravado

    async def test_a_emissao_guarda_o_prefixo_da_chave_nova(self, cliente, sessao_db) -> None:
        tenant = await _preparar(cliente, "trilha-emissao")

        evento = await sessao_db.scalar(
            select(AuditoriaEvento).where(AuditoriaEvento.acao == "tenant.criar")
        )

        assert evento.detalhe == {"prefixo_novo": tenant["api_key_prefix"]}


class TestPrazoEEscopo:
    async def test_prazo_e_escopo_juntos(self, cliente) -> None:
        tenant = await _preparar(cliente, "esc-prazo")

        nova = await _rotacionar(cliente, tenant["api_key"], dias_validade=30, escopos=["leitura"])

        assert nova["api_key_expira_em"] is not None
        assert nova["api_key_escopos"] == ["leitura"]

    async def test_escopo_invalido_e_recusado_no_contrato(self, cliente) -> None:
        tenant = await _preparar(cliente, "esc-invalido")

        resposta = await cliente.post(
            "/v1/me/rotacionar-chave",
            json={"escopos": ["admin"]},
            headers=cabecalho(tenant["api_key"]),
        )

        assert resposta.status_code == 422
