"""Credencial criada com outra credencial nunca pode mais que ela: escopos contidos, prazo não maior.

A rotação tem os casos dela em `tests/test_escopos_chave.py`. Aqui, o vínculo que o tenant autoriza e a credencial que o
consumidor emite para si. Ampliar é operação de plataforma.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.db.models.consumidor import CredencialConsumidor, VinculoConsumidor
from app.db.models.tenant import Tenant
from sqlalchemy import func, select, update

from tests.consumidor_comum import criar_consumidor, criar_tenant, ligar_admin, vincular

DELEGACAO = {"documentos": ["nfe"], "direcoes": ["emitidos"]}


@pytest.fixture
async def partes(cliente, app_teste):
    ligar_admin(app_teste)
    dono = await criar_consumidor(cliente, "dono")
    parceiro = await criar_consumidor(cliente, "parceiro")
    yield dono, parceiro
    app_teste.dependency_overrides.clear()


async def _restringir(cliente, tenant: dict, **pedido: Any) -> dict:
    """A chave do tenant trocada por uma mais restrita."""
    resposta = await cliente.post("/v1/me/rotacionar-chave", json=pedido, headers=tenant["cab"])
    assert resposta.status_code == 200, resposta.text
    nova = resposta.json()
    return {**tenant, "cab": {"X-API-Key": nova["api_key"]}, "expira_em": nova["api_key_expira_em"]}


async def _autorizar(cliente, tenant: dict, parceiro: dict, **pedido: Any) -> Any:
    return await cliente.post(
        "/v1/me/vinculos", json={"consumidor": parceiro["slug"], **pedido}, headers=tenant["cab"]
    )


def _em(dias: float) -> str:
    return (datetime.now(UTC) + timedelta(days=dias)).isoformat()


class TestVinculo:
    @pytest.mark.parametrize(
        ("da_chave", "pedidos", "a_mais"),
        [
            (["emissao"], ["emissao", "leitura", "recebidos"], ["leitura", "recebidos"]),
            (["leitura", "emissao"], ["eventos"], ["eventos"]),
        ],
    )
    async def test_escopo_que_a_chave_nao_tem_e_recusado(
        self, cliente, sessao_db, partes, da_chave, pedidos, a_mais
    ) -> None:
        dono, parceiro = partes
        tenant = await criar_tenant(cliente, dono, escopos=da_chave)

        resposta = await _autorizar(cliente, tenant, parceiro, escopos=pedidos)

        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert resposta.json()["escopos_a_mais"] == a_mais
        assert await sessao_db.scalar(select(func.count(VinculoConsumidor.id))) == 0
        contido = await _autorizar(cliente, tenant, parceiro, escopos=da_chave)
        assert contido.status_code == 201, contido.text

    async def test_prazo_maior_e_recusado_menor_passa_e_omitido_herda(
        self, cliente, partes
    ) -> None:
        dono, parceiro = partes
        tenant = await _restringir(cliente, await criar_tenant(cliente, dono), dias_validade=5)

        maior = await _autorizar(cliente, tenant, parceiro, escopos=["leitura"], expira_em=_em(6))
        assert maior.status_code == 403, maior.text
        assert maior.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert "tempo" in maior.json()["detail"]

        herdado = await _autorizar(cliente, tenant, parceiro, escopos=["leitura"])
        assert herdado.status_code == 201, herdado.text
        assert herdado.json()["expira_em"] == tenant["expira_em"]

        outro = await criar_consumidor(cliente, "outro")
        pedido = _em(4)
        menor = await _autorizar(cliente, tenant, outro, escopos=["leitura"], expira_em=pedido)
        assert menor.status_code == 201, menor.text
        assert datetime.fromisoformat(menor.json()["expira_em"]) == datetime.fromisoformat(pedido)

    async def test_a_credencial_do_vinculo_vence_junto_com_a_chave(
        self, cliente, sessao_db, partes
    ) -> None:
        dono, parceiro = partes
        tenant = await _restringir(cliente, await criar_tenant(cliente, dono), dias_validade=5)
        vinculo = await vincular(cliente, tenant, parceiro, ["leitura"])
        assert (await cliente.get("/v1/apuracoes", headers=vinculo["cab"])).status_code == 200

        prazo = await sessao_db.scalar(
            select(Tenant.api_key_expira_em).where(Tenant.id == uuid.UUID(tenant["id"]))
        )
        gravado = await sessao_db.scalar(
            select(VinculoConsumidor.expira_em).where(VinculoConsumidor.id == vinculo["id"])
        )
        assert gravado == prazo

    async def test_chave_sem_restricao_autoriza_qualquer_escopo_sem_prazo(
        self, cliente, partes
    ) -> None:
        dono, parceiro = partes
        tenant = await criar_tenant(cliente, dono)

        resposta = await _autorizar(
            cliente, tenant, parceiro, escopos=["leitura", "emissao", "eventos", "recebidos"]
        )

        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["expira_em"] is None

    async def test_exportacao_cabe_na_emissao_e_a_leitura_e_conferida(
        self, cliente, partes
    ) -> None:
        """A chave de tenant não tem o escopo `exportacao`: ela já exporta com `emissao`."""
        dono, parceiro = partes
        so_emissao = await criar_tenant(cliente, dono, escopos=["emissao"])
        pedido = {"escopos": ["leitura", "exportacao"], "delegacao": DELEGACAO}

        recusado = await _autorizar(cliente, so_emissao, parceiro, **pedido)
        assert recusado.status_code == 403, recusado.text
        assert recusado.json()["escopos_a_mais"] == ["leitura"]

        completa = await criar_tenant(cliente, dono, escopos=["leitura", "emissao"])
        aceito = await _autorizar(cliente, completa, parceiro, **pedido)
        assert aceito.status_code == 201, aceito.text

    async def test_vinculo_ja_gravado_nao_muda_quando_a_chave_encolhe(
        self, cliente, partes
    ) -> None:
        dono, parceiro = partes
        tenant = await criar_tenant(cliente, dono)
        vinculo = await vincular(cliente, tenant, parceiro, ["leitura", "emissao"])

        restrita = await _restringir(cliente, tenant, escopos=["leitura"], dias_validade=1)

        [listado] = (await cliente.get("/v1/me/vinculos", headers=restrita["cab"])).json()
        assert (listado["escopos"], listado["expira_em"]) == (["leitura", "emissao"], None)
        emitida = await cliente.post(
            f"/v1/consumidor/vinculos/{vinculo['id']}/credencial", headers=parceiro["cab"]
        )
        assert emitida.status_code == 200, emitida.text


class TestCredencialDoConsumidor:
    async def _com_prazo(self, sessao_db, consumidor: dict, dias: int) -> datetime:
        prazo = datetime.now(UTC) + timedelta(days=dias)
        await sessao_db.execute(
            update(CredencialConsumidor)
            .where(CredencialConsumidor.consumidor_id == uuid.UUID(consumidor["id"]))
            .values(expira_em=prazo)
        )
        await sessao_db.commit()
        return prazo

    async def _emitir(self, cliente, consumidor: dict, **pedido: Any) -> Any:
        return await cliente.post(
            "/v1/consumidor/credenciais",
            json={"nome": "nova", "escopos": ["leitura"], **pedido},
            headers=consumidor["cab"],
        )

    async def test_prazo_maior_e_recusado_menor_passa_e_omitido_herda(
        self, cliente, sessao_db, partes
    ) -> None:
        dono, _ = partes
        prazo = await self._com_prazo(sessao_db, dono, 5)

        maior = await self._emitir(cliente, dono, dias_validade=6)
        assert maior.status_code == 403, maior.text
        assert maior.json()["codigo"] == "ESCOPO_INSUFICIENTE"

        herdada = await self._emitir(cliente, dono)
        assert herdada.status_code == 201, herdada.text
        assert datetime.fromisoformat(herdada.json()["expira_em"]) == prazo
        menor = await self._emitir(cliente, dono, dias_validade=4)
        assert menor.status_code == 201, menor.text
        assert datetime.fromisoformat(menor.json()["expira_em"]) < prazo
        quantas = await sessao_db.scalar(
            select(func.count(CredencialConsumidor.id)).where(
                CredencialConsumidor.consumidor_id == uuid.UUID(dono["id"])
            )
        )
        assert quantas == 3, "a recusada não foi gravada"

    async def test_credencial_sem_prazo_emite_qualquer_prazo(self, cliente, partes) -> None:
        dono, _ = partes
        assert (await self._emitir(cliente, dono)).json()["expira_em"] is None
        com_prazo = await self._emitir(cliente, dono, dias_validade=3650)
        assert com_prazo.status_code == 201 and com_prazo.json()["expira_em"] is not None
