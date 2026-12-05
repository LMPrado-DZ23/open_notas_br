"""Estado local de consulta de recibo NFC-e, sem autorizador."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps
from app.db.models.enums import StatusConsultaReciboNfce, coluna_enum


class NfceConsultaRecibo(Base, MixinId, MixinTimestamps):
    """Uma consulta idempotente; seus retornos sintéticos não são prova fiscal."""

    __tablename__ = "nfce_consultas_recibo"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    fiscal_document_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    chave: Mapped[str] = mapped_column(String(44), nullable=False)
    recibo: Mapped[str] = mapped_column(String(15), nullable=False)
    status: Mapped[StatusConsultaReciboNfce] = mapped_column(
        coluna_enum(StatusConsultaReciboNfce, nome="status_nfce_consulta_recibo"),
        nullable=False,
        default=StatusConsultaReciboNfce.PENDENTE,
        server_default=StatusConsultaReciboNfce.PENDENTE.value,
    )
    ultimo_cstat: Mapped[str | None] = mapped_column(String(4))
    ultimo_motivo: Mapped[str | None] = mapped_column(String(500))
    ultima_simulacao_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tentativas: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    simulada: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "fiscal_document_id"],
            ["fiscal_documents.tenant_id", "fiscal_documents.id"],
            name="fk_nfce_consultas_recibo_tenant_documento_fiscal",
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "chave", name="uq_nfce_consultas_recibo_tenant_chave"),
        UniqueConstraint(
            "tenant_id", "fiscal_document_id", name="uq_nfce_consultas_recibo_tenant_documento"
        ),
        Index("ix_nfce_consultas_recibo_tenant_status", "tenant_id", "status"),
    )


__all__ = ["NfceConsultaRecibo"]
