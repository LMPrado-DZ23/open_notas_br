"""XML guardado que não dá para representar responde `REPRESENTACAO_BLOQUEADA`, nunca 500 (DC-e, NFCom, NFAg, NFGás, NF3e).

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
#: As do BP-e, do TM e do TA seguem no lote deles.
ROTAS = sorted(rota for rota in PDF_DE_XML_REAL if "/bpe" not in rota)


@pytest.mark.parametrize("rota", ROTAS)
async def test_xml_ilegivel_e_representacao_bloqueada(
    cliente, sessao_db, cenario, rota: str
) -> None:
    await sessao_db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.tenant_id == cenario["tenant_a"])
        .values(xml_assinado="<outro/>", xml_autorizado="<outro/>")
    )
    await sessao_db.commit()
    caso = CASOS[rota]
    resposta = await _chamar(cliente, rota, caso, cenario["ids"][caso.recurso][0], cenario["cab_a"])
    assert resposta.status_code < 500, (rota, resposta.text)
    assert resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA", (rota, resposta.text)
