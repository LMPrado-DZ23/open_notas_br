"""XML guardado que não dá para representar responde `REPRESENTACAO_BLOQUEADA`, nunca 500 (DC-e, NFCom, NFAg, NFGás, NF3e, BP-e, TM e TA).

Cenário e rotas da varredura de arquivos por consumidor (`tests/test_consumidores_storage.py`).
"""

from __future__ import annotations

import pytest
from app.db.models.invoice import FiscalDocument
from sqlalchemy import update

from tests import seguranca_rotas
from tests.seguranca_rotas import CASOS, _chamar
from tests.test_consumidores_storage import PDF_DE_XML_REAL

cenario = seguranca_rotas.cenario


@pytest.mark.parametrize("rota", sorted(PDF_DE_XML_REAL))
async def test_xml_ilegivel_e_representacao_bloqueada(
    cliente, sessao_db, cenario, rota: str
) -> None:
    await sessao_db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.tenant_id == cenario["tenant_a"])
        .values(xml_assinado="<outro/>", xml_autorizado="<outro/>")
    )
    # O TA é reconhecido pela raiz do XML gravado (raiz ilegível é BP-e normal): o dele mantém a raiz e perde o conteúdo.
    ta = "<BPeTA xmlns='http://www.portalfiscal.inf.br/bpe'/>"
    await sessao_db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.chave == cenario["ids"]["bpe_ta"][0])
        .values(xml_assinado=ta, xml_autorizado=ta)
    )
    await sessao_db.commit()
    caso = CASOS[rota]
    resposta = await _chamar(cliente, rota, caso, cenario["ids"][caso.recurso][0], cenario["cab_a"])
    assert resposta.status_code < 500, (rota, resposta.text)
    assert resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA", (rota, resposta.text)
