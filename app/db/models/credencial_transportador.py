"""Registro do transportador guardado no cofre (ONB-073): RNTRC, TAF ou registro estadual, por CNPJ."""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKey,
    LargeBinary,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps


class CredencialTransportador(Base, MixinId, MixinTimestamps):
    """Um número por `(tenant, cnpj, tipo)`, selado (AAD = tenant + CNPJ + tipo). A API só devolve metadados."""

    __tablename__ = "credenciais_transportador"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    #: CNPJ do estabelecimento emitente, na forma canônica.
    cnpj: Mapped[str] = mapped_column(String(14), nullable=False)
    #: `rntrc`, `taf` ou `registro_estadual`.
    tipo: Mapped[str] = mapped_column(String(20), nullable=False)
    numero_selado: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    #: Informada pelo dono; o motor a devolve na leitura e não decide por ela.
    validade: Mapped[date | None] = mapped_column(Date)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "cnpj", "tipo", name="uq_credenciais_transportador_tenant_cnpj_tipo"
        ),
        CheckConstraint("tipo in ('rntrc', 'taf', 'registro_estadual')", name="tipo_valido"),
    )


__all__ = ["CredencialTransportador"]
