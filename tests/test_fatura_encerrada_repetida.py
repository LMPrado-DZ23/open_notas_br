"""Pedido repetido de fatura já encerrada (autorizada ou cancelada) devolve a situação gravada, sem emitir.

A integração (DZ23/Brizu) e o lote reaproveitavam a fatura de qualquer situação que não fosse AUTORIZADA: a NFS-e
cancelada voltava como emitida agora (201, `ja_existia=false`) e o lote a contava como "autorizado". Rota real do
parceiro e do lote, NFS-e no adaptador simulado, cancelamento pela rota de emissões.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.session import obter_sessionmaker
from app.nfse.resiliencia import registro_padrao
from sqlalchemy import func, select

from tests.test_integracoes import cabecalho, pronto, tenant
from tests.test_lotes import csv_de

__all__ = ["pronto", "tenant"]

CANCELAMENTO = {"c_motivo": "1", "x_motivo": "Cliente desistiu do servico antes da execucao"}
PARCEIROS = {
    "dz23": ("/v1/integracoes/dz23/vendas", {"valor": 50.00, "descricao": "Servico"}),
    "brizu": ("/v1/integracoes/brizu/atendimentos", {"valor": 30.00, "servico": "Corte"}),
}


@pytest.fixture(autouse=True)
def _circuito_zerado():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _cancelar(cliente, tenant_: dict[str, Any], invoice_id: str) -> None:
    resposta = await cliente.post(
        f"/v1/emissoes/{invoice_id}/cancelamento", json=CANCELAMENTO, headers=cabecalho(tenant_)
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["status"] == StatusFatura.CANCELADA.value


async def _situacao(chave_idempotencia: str) -> tuple[str, StatusFatura, int]:
    """`(invoice_id, status, documentos com chave)` da fatura, lidos por uma sessão nova."""
    async with obter_sessionmaker()() as outra:
        fatura = await outra.scalar(
            select(Invoice).where(Invoice.idempotency_key == chave_idempotencia)
        )
        assert fatura is not None
        documentos = await outra.scalar(
            select(func.count())
            .select_from(FiscalDocument)
            .where(FiscalDocument.invoice_id == fatura.id, FiscalDocument.chave.is_not(None))
        )
        return str(fatura.id), fatura.status, documentos


@pytest.mark.parametrize("cancelada", [False, True], ids=["autorizada", "cancelada"])
@pytest.mark.parametrize("parceiro", PARCEIROS)
async def test_integracao_repetida_devolve_a_situacao_gravada(
    cliente, pronto, parceiro: str, cancelada: bool
) -> None:
    rota, dados = PARCEIROS[parceiro]
    payload = {"evento_id": f"{parceiro}-encerrada-{cancelada}", **dados}
    primeira = await cliente.post(rota, json=payload, headers=cabecalho(pronto))
    assert primeira.status_code == 201, primeira.text
    invoice_id = primeira.json()["invoice_id"]
    if cancelada:
        await _cancelar(cliente, pronto, invoice_id)

    segunda = await cliente.post(rota, json=payload, headers=cabecalho(pronto))

    assert segunda.status_code == 200, segunda.text
    esperado = StatusFatura.CANCELADA if cancelada else StatusFatura.AUTORIZADA
    assert segunda.json()["ja_existia"] is True
    assert (segunda.json()["status"], segunda.json()["invoice_id"]) == (esperado.value, invoice_id)
    assert await _situacao(primeira.json()["idempotency_key"]) == (invoice_id, esperado, 1)


@pytest.mark.parametrize("cancelada", [False, True], ids=["autorizada", "cancelada"])
async def test_lote_repetido_devolve_a_situacao_gravada(cliente, pronto, cancelada: bool) -> None:
    chave = f"lote-encerrada-{int(cancelada)}"
    conteudo = csv_de(f"{chave},40.00,Corte,,,")

    async def processar() -> dict[str, Any]:
        resposta = await cliente.post(
            "/v1/lotes?processar_agora=true",
            files={"arquivo": ("lote.csv", conteudo, "text/csv")},
            headers=cabecalho(pronto),
        )
        assert resposta.status_code == 200, resposta.text
        return resposta.json()

    primeiro = await processar()
    assert primeiro["relatorio"][0]["status"] == "autorizado", primeiro
    invoice_id, _, _ = await _situacao(chave)
    if cancelada:
        await _cancelar(cliente, pronto, invoice_id)

    segundo = await processar()

    esperado = StatusFatura.CANCELADA if cancelada else StatusFatura.AUTORIZADA
    linha = segundo["relatorio"][0]
    assert (linha["status"], linha["situacao"], linha["invoice_id"]) == (
        "ja_existia",
        esperado.value,
        invoice_id,
    )
    assert segundo["sucesso"] == 1
    assert await _situacao(chave) == (invoice_id, esperado, 1)
