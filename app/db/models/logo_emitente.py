"""Logotipo do emitente por tenant e documento (migration 0105)."""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Integer, LargeBinary, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps


class LogoEmitente(Base, MixinId, MixinTimestamps):
    """`imagem` é a cópia regravada pelo motor, nunca o arquivo recebido; os demais campos descrevem o recebido."""

    __tablename__ = "logos_emitente"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    #: CNPJ (inclusive alfanumérico) ou CPF, sem pontuação.
    documento: Mapped[str] = mapped_column(String(14), nullable=False)
    imagem: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    formato: Mapped[str] = mapped_column(String(4), nullable=False)
    largura: Mapped[int] = mapped_column(Integer, nullable=False)
    altura: Mapped[int] = mapped_column(Integer, nullable=False)
    bytes_recebidos: Mapped[int] = mapped_column(Integer, nullable=False)
    referencia: Mapped[str | None] = mapped_column(String(120))

    __table_args__ = (
        UniqueConstraint("tenant_id", "documento", name="uq_logos_emitente_tenant_documento"),
    )

    def __repr__(self) -> str:
        """Sem o documento (pode ser CPF) nem a imagem: o objeto pode cair num log."""
        return f"<LogoEmitente {self.id}>"
