"""Pela rota: a consulta de um documento que fica sem resposta diz que a nota pode ter sido processada.

Revisão fault4 (R2) e o acabamento pedido depois: cada família cujo `pode_ter_sido_processada` passou a verdadeiro é
chamada com o autorizador caindo (tempo esgotado) e respondendo SOAP Fault. Confere o código, o campo, o `retryable` e
que nada foi gravado (documentos, eventos e o estado do `/v2` iguais antes e depois). O cenário é o de
`tests/seguranca_rotas.py`; aqui só se acrescentam os endpoints da NFAg, da NFGás e da NF3e na UF do cenário e se põe
em `situacao_incerta` o documento do `/v2`, que só então vai ao autorizador.

As reconsultas de evento (NF3e no `/v2`, evento recebido) precisam de um evento incerto, e a NF-e e a NFC-e do `/v2`, de
um documento com UF, que o cenário não tem: estão em `test_nf3e_contrato_v2.py`, `test_onb_desacordo_pela_rota.py` e
`test_contrato_v2.py`.
"""

from __future__ import annotations

import pytest
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from sqlalchemy import func, select, update

from tests import seguranca_rotas
from tests.seguranca_rotas import CASOS, _chamar
from tests.test_rotas_sem_500_na_falha_do_autorizador import _Falha

cenario = seguranca_rotas.cenario

ROTAS = (
    "GET /v1/nfe/{chave}/situacao",
    "GET /v1/nfce/{chave}/situacao",
    "POST /v1/nfe/recibos/{recibo}",
    "GET /v1/transportes/consulta",
    "POST /v1/bpe/{chave}/consultar",
    "POST /v1/bpe-tm/{chave}/consultar",
    "POST /v1/bpe-ta/{chave}/consultar",
    "POST /v1/dce/{chave}/consultar",
    "POST /v1/nf3e/{chave}/consultar",
    "POST /v1/nfcom/{chave}/consultar",
    "POST /v1/nfag/{chave}/consultar",
    "POST /v1/nfgas/{chave}/consultar",
    "POST /v2/bpe/documentos/{referencia}/reconsultar",
    "POST /v2/dce/documentos/{referencia}/reconsultar",
    "POST /v2/nf3e/documentos/{referencia}/reconsultar",
    "POST /v2/nfcom/documentos/{referencia}/reconsultar",
    "POST /v2/nfag/documentos/{referencia}/reconsultar",
    "POST /v2/nfgas/documentos/{referencia}/reconsultar",
    "POST /v2/cte/documentos/{referencia}/reconsultar",
    "POST /v2/cteos/documentos/{referencia}/reconsultar",
    "POST /v2/cte-simplificado/documentos/{referencia}/reconsultar",
    "POST /v2/mdfe/documentos/{referencia}/reconsultar",
)

#: A consulta de CT-e OS e de MDF-e na v1 é a mesma rota da de CT-e (`GET /v1/transportes/consulta`), pela chave.
_TRANSPORTES = {"referencia_cteos": "cteos", "referencia_mdfe": "mdfe"}


async def _foto(sessao_db) -> tuple:
    sessao_db.expire_all()
    documentos = (
        await sessao_db.execute(
            select(
                FiscalDocument.id,
                FiscalDocument.codigo_status,
                FiscalDocument.xml_autorizado.is_(None),
            ).order_by(FiscalDocument.id)
        )
    ).all()
    v2 = (
        await sessao_db.execute(
            select(DocumentoV2.id, DocumentoV2.estado, DocumentoV2.rejeicao).order_by(
                DocumentoV2.id
            )
        )
    ).all()
    eventos = await sessao_db.scalar(select(func.count()).select_from(NfeEvento))
    eventos_v2 = await sessao_db.scalar(select(func.count()).select_from(EventoV2))
    return documentos, v2, eventos, eventos_v2


@pytest.mark.parametrize("modo", ["queda", "fault"])
@pytest.mark.parametrize("rota", ROTAS)
async def test_consulta_sem_resposta_diz_que_a_nota_pode_ter_sido_processada(
    rota, modo, cliente, app_teste, sessao_db, cenario
) -> None:
    for modelo in ("66", "75", "76"):
        for servico in ServicoSefaz:
            sessao_db.add(
                WebserviceSefaz(
                    uf="GO",
                    ambiente="2",
                    modelo=modelo,
                    servico=servico,
                    url="https://homologacao.sefaz.invalida/ws",
                    versao_soap="1.2",
                    versao_layout="1.00",
                    fonte_url="https://www.nfe.fazenda.gov.br/portal/",
                )
            )
    caso = CASOS[rota]
    de_a, _inexistente = cenario["ids"][caso.recurso]
    if rota.startswith("POST /v2/"):
        await sessao_db.execute(
            update(DocumentoV2)
            .where(DocumentoV2.referencia == de_a)
            .values(estado="situacao_incerta")
        )
    await sessao_db.commit()
    falha = _Falha(modo)
    for dependencia in list(app_teste.dependency_overrides):
        if getattr(dependencia, "__name__", "").startswith("obter_transporte"):
            app_teste.dependency_overrides[dependencia] = lambda: falha

    antes = await _foto(sessao_db)
    resposta = await _chamar(cliente, rota, caso, de_a, cenario["cab_a"])
    corpo = resposta.json()
    esperado = (504, "AUTORIZADOR_INACESSIVEL") if modo == "queda" else (502, "AUTORIZADOR_RECUSOU")
    assert (resposta.status_code, corpo.get("codigo")) == esperado, resposta.text
    assert corpo["pode_ter_sido_processada"] is True, corpo
    assert corpo["retryable"] is True, corpo
    assert "não emita de novo" in corpo["proxima_acao"], corpo
    assert await _foto(sessao_db) == antes


@pytest.mark.parametrize("modo", ["queda", "fault"])
@pytest.mark.parametrize("recurso", sorted(_TRANSPORTES))
async def test_consulta_de_transporte_pela_v1_sem_resposta(
    recurso, modo, cliente, app_teste, sessao_db, cenario
) -> None:
    """CT-e OS e MDF-e pela v1: a chave do documento do cenário do `/v2` na mesma rota da consulta de CT-e."""
    referencia, _ = cenario["ids"][recurso]
    documento = await sessao_db.scalar(
        select(FiscalDocument)
        .join(DocumentoV2, DocumentoV2.fiscal_document_id == FiscalDocument.id)
        .where(DocumentoV2.referencia == referencia)
    )
    assert documento is not None and documento.chave
    chave = documento.chave
    caso = CASOS["GET /v1/transportes/consulta"]
    falha = _Falha(modo)
    for dependencia in list(app_teste.dependency_overrides):
        if getattr(dependencia, "__name__", "").startswith("obter_transporte"):
            app_teste.dependency_overrides[dependencia] = lambda: falha
    antes = await _foto(sessao_db)
    resposta = await _chamar(cliente, "GET /v1/transportes/consulta", caso, chave, cenario["cab_a"])
    corpo = resposta.json()
    esperado = (504, "AUTORIZADOR_INACESSIVEL") if modo == "queda" else (502, "AUTORIZADOR_RECUSOU")
    assert (resposta.status_code, corpo.get("codigo")) == esperado, resposta.text
    assert (corpo["pode_ter_sido_processada"], corpo["retryable"]) == (True, True), corpo
    assert await _foto(sessao_db) == antes
