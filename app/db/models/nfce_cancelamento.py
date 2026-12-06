"""Intenção local de cancelamento NFC-e, sem registro no autorizador."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps
from app.db.models.enums import AmbienteFiscal, StatusCancelamentoNfce, coluna_enum


class NfceCancelamento(Base, MixinId, MixinTimestamps):
    """Pedido local idempotente; não representa cancelamento fiscal autorizado."""

    __tablename__ = "nfce_cancelamentos"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    fiscal_document_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    chave: Mapped[str] = mapped_column(String(44), nullable=False)
    justificativa: Mapped[str] = mapped_column(String(255), nullable=False)
    #: Identificador opaco da credencial/usuário que abriu a intenção; nunca token ou PII.
    solicitado_por: Mapped[str] = mapped_column(String(120), nullable=False)
    #: Proveniência controlada da identidade (`api_key`, `usuario`, `interno` ou `legado`).
    origem: Mapped[str] = mapped_column(String(16), nullable=False)
    ambiente: Mapped[AmbienteFiscal] = mapped_column(
        coluna_enum(AmbienteFiscal, nome="ambiente_nfce_cancelamento"),
        nullable=False,
    )
    status: Mapped[StatusCancelamentoNfce] = mapped_column(
        coluna_enum(StatusCancelamentoNfce, nome="status_nfce_cancelamento"),
        nullable=False,
        default=StatusCancelamentoNfce.PENDENTE,
        server_default=StatusCancelamentoNfce.PENDENTE.value,
    )
    ultimo_cstat: Mapped[str | None] = mapped_column(String(4))
    ultimo_motivo: Mapped[str | None] = mapped_column(String(500))
    ultima_simulacao_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    simulada: Mapped[bool] = mapped_column(nullable=False, default=False, server_default="false")
    #: Artefato local assinado; não é prova de transmissão ou autorização.
    xml_evento_preparado: Mapped[str | None] = mapped_column(Text)
    evento_preparado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    certificado_fingerprint_sha256: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        CheckConstraint(
            "length(btrim(solicitado_por)) > 0",
            name="ck_nfce_cancelamentos_solicitado_por_valido",
        ),
        CheckConstraint(
            "origem IN ('api_key', 'usuario', 'interno', 'legado')",
            name="ck_nfce_cancelamentos_origem",
        ),
        CheckConstraint(
            "certificado_fingerprint_sha256 IS NULL OR length(certificado_fingerprint_sha256) = 64",
            name="ck_nfce_cancelamentos_fingerprint_sha256",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "fiscal_document_id"],
            ["fiscal_documents.tenant_id", "fiscal_documents.id"],
            name="fk_nfce_cancelamentos_tenant_documento_fiscal",
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "chave", name="uq_nfce_cancelamentos_tenant_chave"),
        UniqueConstraint(
            "tenant_id", "fiscal_document_id", name="uq_nfce_cancelamentos_tenant_documento"
        ),
        Index("ix_nfce_cancelamentos_tenant_status", "tenant_id", "status"),
    )


__all__ = ["NfceCancelamento"]
