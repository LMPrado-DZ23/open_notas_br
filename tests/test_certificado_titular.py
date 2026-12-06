"""Regressão: certificado ativo tem de pertencer ao CNPJ do emitente.

A NFS-e já compara titular e prestador (com procuração como alternativa). NF-e, CT-e e
MDF-e assinavam com o certificado do tenant sem olhar o CNPJ do emitente do pedido: o
documento saía assinado por outro titular e só a SEFAZ reclamava — depois de reservar
número e transmitir.
"""

from __future__ import annotations

import pytest
from app.db.models.invoice import FiscalDocument
from sqlalchemy import func, select

from tests.test_cte_transmissao import cte
from tests.test_nfe_emissao_servico import PEDIDO

CNPJ_DO_CERTIFICADO = "11222333000181"
CNPJ_OUTRO = "64339333000122"


async def test_nfe_recusa_certificado_de_outro_cnpj(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    pedido = {**PEDIDO, "emitente": {**PEDIDO["emitente"], "cnpj": CNPJ_OUTRO}}
    resposta = await cliente.post(
        "/v1/nfe/emitir",
        json=pedido,
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "cnpj-divergente-0001"},
    )
    assert resposta.status_code == 422, resposta.text
    assert "certificado" in resposta.text.lower()

    emitidos = await sessao_db.scalar(select(func.count()).select_from(FiscalDocument))
    assert emitidos == 0, "documento foi persistido mesmo com titular divergente"


async def test_cte_recusa_certificado_de_outro_cnpj(
    cliente, tenant_pronto, endpoint_cte, transporte_falso, sessao_db
) -> None:
    corpo = cte(data_emissao="2026-11-26T12:00:00")
    corpo["emitente"]["cnpj"] = CNPJ_OUTRO

    resposta = await cliente.post(
        "/v1/transportes/cte/emitir",
        json=corpo,
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422, resposta.text
    assert "certificado" in resposta.text.lower()


@pytest.fixture
async def endpoint_cte(sessao_db):
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    sessao_db.add(
        WebserviceSefaz(
            modelo="57",
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.CTE_RECEPCAO_SINC,
            url="https://cte-homologacao.svrs.rs.gov.br/ws/CTeRecepcaoSincV4/CTeRecepcaoSincV4.asmx",
            versao_layout="4.00",
            versao_soap="1.2",
            fonte_url="https://www.cte.fazenda.gov.br/portal/listaConteudo.aspx",
            autorizador="SVRS",
        )
    )
    await sessao_db.commit()
    return {"uf": "GO"}
