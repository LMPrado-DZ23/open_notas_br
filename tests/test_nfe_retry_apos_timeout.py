"""Regressão: retry com a mesma Idempotency-Key após timeout não pode duplicar fatura.

Antes: a segunda chamada criava outra `invoices` com a mesma chave e estourava
`uq_invoices_tenant_idempotency_key` (500). Depois: devolve 504 com a chave e a
instrução de consultar a situação, sem gravar fatura nova.
"""

from __future__ import annotations

from app.db.models.invoice import Invoice
from app.nfe.transporte import ErroTransporte
from sqlalchemy import func, select

from tests.test_nfe_emissao_servico import PEDIDO

CHAVE_IDEMPOTENCIA = "retry-apos-timeout-0001"


async def test_retry_apos_timeout_devolve_504_sem_duplicar_fatura(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raise ErroTransporte("timeout simulado no envio")

    transporte_falso["impl"] = cai
    cabecalho = {**tenant_pronto["cabecalho"], "Idempotency-Key": CHAVE_IDEMPOTENCIA}

    primeira = await cliente.post("/v1/nfe/emitir", json=PEDIDO, headers=cabecalho)
    assert primeira.status_code == 504, primeira.text

    segunda = await cliente.post("/v1/nfe/emitir", json=PEDIDO, headers=cabecalho)
    assert segunda.status_code == 504, segunda.text
    assert "situacao" in segunda.text, segunda.text

    faturado = await sessao_db.scalar(
        select(func.count())
        .select_from(Invoice)
        .where(
            Invoice.tenant_id == tenant_pronto["tenant"]["id"],
            Invoice.idempotency_key == CHAVE_IDEMPOTENCIA,
        )
    )
    assert faturado == 1, f"retry criou {faturado} faturas para a mesma chave"
