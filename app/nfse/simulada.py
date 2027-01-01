"""A NFS-e de simulação fala com o dublê, venha de que rota ou tarefa vier (ONB-070).

O critério é o de `app.contrato_v2.documento_simulado`: quem decide é o registro do `/v2`, não a configuração da instalação
nem o que o pedido diz. A decisão tem lugar próprio porque a NFS-e nacional não usa SOAP, e a mensagem do município
identifica a nota pelo RPS, não por chave. O registro é achado pela chave de idempotência da fatura, que existe antes de
haver documento.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import recusa_de_simulacao
from app.core.idempotencia_corpo import nota_do_v2
from app.core.resiliencia import marcar_resposta_simulada
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, Invoice
from app.nfse.abrasf204.driver import TransporteSoapAbrasf
from app.nfse.abrasf204.simulador import MunicipioSimulado
from app.nfse.adapter import SefinAdapter
from app.nfse.factory import duble_da_nota


async def _registro(sessao: AsyncSession, tenant_id: uuid.UUID, chave: str) -> DocumentoV2 | None:
    """O registro dono da fatura (`app.api.v2.nfse.chave_da_fatura`); `None` na fatura que nasceu na v1."""
    nota = nota_do_v2(chave)
    if nota is None:
        return None
    modelo, referencia = nota
    registro: DocumentoV2 | None = await sessao.scalar(
        select(DocumentoV2).where(
            DocumentoV2.tenant_id == tenant_id,
            DocumentoV2.modelo == modelo,
            DocumentoV2.referencia == referencia,
        )
    )
    return registro


async def nota_simulada(sessao: AsyncSession, invoice: Invoice) -> bool:
    registro = await _registro(sessao, invoice.tenant_id, invoice.idempotency_key or "")
    return registro is not None and registro.ambiente == "simulacao"


async def adapter_da_nota(
    sessao: AsyncSession,
    invoice: Invoice,
    adapter: SefinAdapter | None,
    documento: FiscalDocument | None = None,
) -> SefinAdapter | None:
    """O adaptador da SEFIN para esta nota: na simulada, sempre o dublê; na real, o que veio."""
    if not await nota_simulada(sessao, invoice):
        return adapter
    marcar_resposta_simulada()
    return await duble_da_nota(sessao, invoice, documento)


async def transporte_da_nota(
    sessao: AsyncSession, invoice: Invoice, transporte: TransporteSoapAbrasf
) -> TransporteSoapAbrasf:
    """O transporte do município para esta nota: na simulada, sempre o município simulado."""
    if not await nota_simulada(sessao, invoice):
        return transporte
    marcar_resposta_simulada()
    return MunicipioSimulado()


async def conferir_substituicao(sessao: AsyncSession, original: Invoice, chave: str) -> None:
    """A substituta tem de nascer com a mesma natureza da original: pela v1 ela não teria o registro da simulação."""
    antiga = await _registro(sessao, original.tenant_id, original.idempotency_key or "")
    nova = await _registro(sessao, original.tenant_id, chave)
    if antiga is None or antiga.ambiente != "simulacao":
        return
    if nova is None or nova.ambiente != "simulacao":
        raise recusa_de_simulacao(
            "a NFS-e foi emitida em simulação; a substituta desta rota sairia como nota real",
            f"use POST /v2/{antiga.modelo}/documentos/{antiga.referencia}/substituicao",
        )


__all__ = ["adapter_da_nota", "conferir_substituicao", "nota_simulada", "transporte_da_nota"]
