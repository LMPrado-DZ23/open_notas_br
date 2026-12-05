"""Regressão: replay de CT-e/MDF-e com a mesma chave não retransmite nem estoura.

Antes: a rota não olhava documento existente. O replay transmitia de novo e morria em
`uq_fiscal_documents_tenant_chave` (500) — depois de uma segunda chamada ao autorizador.
Depois: sucesso anterior devolve a prova gravada; tentativa sem confirmação devolve 504
com a instrução de consultar. Nenhuma das duas retransmite.
"""

from __future__ import annotations

import pytest
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe.transporte import ErroTransporte
from sqlalchemy import select

from tests.test_cte_transmissao import cte, ret_cte

CORPO = None


@pytest.fixture
async def endpoint_cte(sessao_db):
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


async def test_replay_apos_sucesso_devolve_prova_sem_retransmitir(
    cliente, tenant_pronto, endpoint_cte, transporte_falso
) -> None:
    chamadas = {"n": 0}

    async def conta(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        chamadas["n"] += 1
        return ret_cte(cstat="100")

    transporte_falso["impl"] = conta
    cabecalho = tenant_pronto["cabecalho"]
    corpo = cte(data_emissao="2026-11-26T12:00:00")

    primeira = await cliente.post("/v1/transportes/cte/emitir", json=corpo, headers=cabecalho)
    assert primeira.status_code == 200, primeira.text
    assert primeira.json()["autorizado"] is True

    segunda = await cliente.post("/v1/transportes/cte/emitir", json=corpo, headers=cabecalho)
    assert segunda.status_code == 200, segunda.text
    assert segunda.json()["autorizado"] is True
    assert segunda.json()["protocolo"] == primeira.json()["protocolo"]
    assert chamadas["n"] == 1, f"replay transmitiu {chamadas['n']} vezes"


async def test_replay_apos_timeout_devolve_504_sem_retransmitir(
    cliente, tenant_pronto, endpoint_cte, transporte_falso, sessao_db
) -> None:
    from app.db.models.invoice import FiscalDocument

    async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raise ErroTransporte("timeout")

    transporte_falso["impl"] = cai
    cabecalho = tenant_pronto["cabecalho"]
    corpo = cte(data_emissao="2026-11-26T12:00:00")

    primeira = await cliente.post("/v1/transportes/cte/emitir", json=corpo, headers=cabecalho)
    assert primeira.status_code == 504, primeira.text

    gravado = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.chave == corpo["chave"])
    )
    assert gravado is not None and gravado.codigo_status == "SEM_CONF"
    assert gravado.xml_assinado, "XML assinado não foi preservado na tentativa sem confirmação"

    chamadas = {"n": 0}

    async def conta(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        chamadas["n"] += 1
        return ret_cte(cstat="100")

    transporte_falso["impl"] = conta
    segunda = await cliente.post("/v1/transportes/cte/emitir", json=corpo, headers=cabecalho)
    assert segunda.status_code == 504, segunda.text
    assert "consulte a chave" in segunda.text.lower(), segunda.text
    assert chamadas["n"] == 0, "retry após timeout transmitiu de novo antes de consultar"
