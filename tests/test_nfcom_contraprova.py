"""NFCom: pontos levantados na contraprova do lote (escopo da consulta, retorno incompleto, CNPJ, DANFE-COM,
totais, numeração reaproveitada e trilha de auditoria). Cada teste cita o ponto e a fonte."""

from __future__ import annotations

import pytest
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from sqlalchemy import select, update

from tests import nfcom_comum as c


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfcom(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


async def _unico(modelo):
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(modelo))).one()


async def _sem_resposta(cliente, tenant, transporte_falso) -> str:
    """Emite pelo v1 com o autorizador mudo: a NFCom fica gravada sem confirmação."""

    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    resposta = await cliente.post(
        "/v1/nfcom/emitir",
        json={"serie": 1, "emitente": c.emitente(), "documento": c.documento()},
        headers=tenant["cabecalho"],
    )
    assert resposta.status_code == 504, resposta.text
    return (await _unico(FiscalDocument)).chave


async def test_ponto_4_consulta_ao_autorizador_exige_o_escopo_de_transmissao(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    """Como `POST /v1/nfe/{chave}/reconciliar` (app/api/v1/nfe_consulta.py): chave legada não consulta."""
    chave = await _sem_resposta(cliente, tenant, transporte_falso)
    chamadas: list[bytes] = []

    async def registra(*, url, corpo, timeout_s):
        chamadas.append(corpo)
        return c.ret_cons_sit(chave)

    transporte_falso["impl"] = registra
    await sessao_db.execute(update(Tenant).values(api_key_escopos=None))
    await sessao_db.commit()

    resposta = await cliente.post(f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"])

    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
    assert chamadas == []
