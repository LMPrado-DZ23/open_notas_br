"""Fila operacional para regularização local de NFC-e emitida offline.

Esta tabela não representa autorização fiscal. Ela guarda apenas a intenção de
reprocessamento e os retornos sintéticos usados no ambiente de testes. O
`FiscalDocument` só recebe protocolo/XML autorizado pelo fluxo de reconciliação
com prova correspondente.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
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
from app.db.models.enums import AmbienteFiscal, StatusRegularizacao, coluna_enum


class NfceRegularizacao(Base, MixinId, MixinTimestamps):
    """Intenção idempotente de regularizar uma NFC-e offline posteriormente."""

    __tablename__ = "nfce_regularizacoes"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    fiscal_document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
    )
    chave: Mapped[str] = mapped_column(String(44), nullable=False)
    uf: Mapped[str] = mapped_column(String(2), nullable=False)
    ambiente: Mapped[AmbienteFiscal] = mapped_column(
        coluna_enum(AmbienteFiscal, nome="ambiente_nfce_regularizacao"),
        nullable=False,
        default=AmbienteFiscal.HOMOLOGACAO,
        server_default=AmbienteFiscal.HOMOLOGACAO.value,
    )
    status: Mapped[StatusRegularizacao] = mapped_column(
        coluna_enum(StatusRegularizacao, nome="status_nfce_regularizacao"),
        nullable=False,
        default=StatusRegularizacao.PENDENTE,
        server_default=StatusRegularizacao.PENDENTE.value,
    )
    tentativas: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    ultimo_cstat: Mapped[str | None] = mapped_column(String(4))
    ultimo_motivo: Mapped[str | None] = mapped_column(String(500))
    ultima_tentativa_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    simulada: Mapped[bool] = mapped_column(nullable=False, default=False, server_default="false")
    epec_tp_evento: Mapped[str | None] = mapped_column(String(6))
    epec_cstat_lote: Mapped[str | None] = mapped_column(String(4))
    epec_motivo_lote: Mapped[str | None] = mapped_column(String(500))
    epec_cstat_evento: Mapped[str | None] = mapped_column(String(4))
    epec_motivo_evento: Mapped[str | None] = mapped_column(String(500))
    epec_protocolo: Mapped[str | None] = mapped_column(String(20))
    epec_aceito: Mapped[bool | None] = mapped_column()
    epec_atualizado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "fiscal_document_id"],
            ["fiscal_documents.tenant_id", "fiscal_documents.id"],
            name="fk_nfce_regularizacoes_tenant_documento_fiscal",
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "chave", name="uq_nfce_regularizacoes_tenant_chave"),
        UniqueConstraint(
            "tenant_id", "fiscal_document_id", name="uq_nfce_regularizacoes_tenant_documento"
        ),
        Index("ix_nfce_regularizacoes_tenant_status", "tenant_id", "status"),
        Index("ix_nfce_regularizacoes_fila", "status", "ultima_tentativa_em"),
    )


__all__ = ["NfceRegularizacao"]
