"""Quando a NFS-e foi recusada: o último evento `rejeitada` da fatura, gravado junto com o estado (`_registrar_falha`)."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import datetime

from sqlalchemy import ColumnElement, ScalarSelect, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.invoice import Invoice, InvoiceEvent

EVENTO_DE_RECUSA = "rejeitada"


def data_da_recusa() -> ScalarSelect[datetime]:
    """A data da recusa da fatura da consulta de fora, como subconsulta correlacionada."""
    return (
        select(func.max(InvoiceEvent.created_at))
        .where(*_da_recusa(Invoice.tenant_id), InvoiceEvent.invoice_id == Invoice.id)
        .correlate(Invoice)
        .scalar_subquery()
    )


def _da_recusa(tenant_id: object) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    return (InvoiceEvent.tenant_id == tenant_id, InvoiceEvent.tipo == EVENTO_DE_RECUSA)


async def datas_de_recusa(
    sessao: AsyncSession, tenant_id: uuid.UUID, faturas: Collection[uuid.UUID]
) -> dict[uuid.UUID, datetime]:
    """A data da recusa de cada fatura dada que tem uma, numa consulta só."""
    if not faturas:
        return {}
    linhas = await sessao.execute(
        select(InvoiceEvent.invoice_id, func.max(InvoiceEvent.created_at))
        .where(*_da_recusa(tenant_id), InvoiceEvent.invoice_id.in_(faturas))
        .group_by(InvoiceEvent.invoice_id)
    )
    return {fatura: quando for fatura, quando in linhas}


__all__ = ["data_da_recusa", "datas_de_recusa"]
