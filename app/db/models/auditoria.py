"""Evento de auditoria: linha imutável, garantida por trigger no banco (C1).

Sem `updated_at` de propósito: o que não pode ser alterado não tem "última modificação". O `DELETE` também
é recusado pelo banco — `tenant_id` usa `ON DELETE SET NULL` para o caso de a empresa ser removida, mas a
linha continua existindo com o fato registrado.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId


class AuditoriaEvento(Base, MixinId):
    __tablename__ = "auditoria_eventos"

    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tenants.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: Consumidor que agiu (dono do tenant ou vinculado), resolvido na autenticação (ADR 0015). Sem FK de
    #: propósito: a linha é imutável e não pode depender do consumidor continuar existindo. `NULL` = ação sem
    #: credencial de consumidor (worker, plataforma, linhas anteriores à 0043).
    consumidor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    acao: Mapped[str] = mapped_column(String(60), nullable=False)
    recurso_tipo: Mapped[str] = mapped_column(String(40), nullable=False)
    recurso_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    ator: Mapped[str] = mapped_column(String(120), nullable=False)
    resultado: Mapped[str | None] = mapped_column(String(40), nullable=True)
    detalhe: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    __table_args__ = (Index("ix_auditoria_eventos_consumidor", "consumidor_id", "criado_em"),)
