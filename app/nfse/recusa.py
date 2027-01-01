"""Quando a NFS-e foi recusada: o último evento `rejeitada` da fatura, gravado junto com o estado (`_registrar_falha`)."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.invoice import InvoiceEvent

EVENTO_DE_RECUSA = "rejeitada"


async def datas_de_recusa(
    sessao: AsyncSession, tenant_id: uuid.UUID, faturas: Collection[uuid.UUID]
) -> dict[uuid.UUID, datetime]:
    """A data da recusa de cada fatura dada que tem uma, numa consulta só."""
    if not faturas:
        return {}
    linhas = await sessao.execute(
        select(InvoiceEvent.invoice_id, func.max(InvoiceEvent.created_at))
        .where(
            InvoiceEvent.tenant_id == tenant_id,
            InvoiceEvent.tipo == EVENTO_DE_RECUSA,
            InvoiceEvent.invoice_id.in_(faturas),
        )
        .group_by(InvoiceEvent.invoice_id)
    )
    return {fatura: quando for fatura, quando in linhas}


__all__ = ["datas_de_recusa"]
