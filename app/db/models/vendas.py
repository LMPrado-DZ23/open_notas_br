"""Venda/pedido → documento (V7 §10.2): regras da empresa e a venda que dispara a emissão.

O documento fiscal continua nas tabelas de sempre (`documentos_v2` para NF-e/NFC-e, `invoices` para NFS-e). Aqui
fica só o que a venda acrescenta: o corpo recebido (para emitir quando o gatilho chegar), o hash canônico
(idempotência por escopo e payload), o modelo decidido e a regra que decidiu.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps


class RegrasDocumento(Base, MixinId, MixinTimestamps):
    """Lista ordenada de regras gatilho → condição → ação de um tenant; a primeira que casa decide."""

    __tablename__ = "regras_documento"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    #: Cresce a cada gravação; a venda guarda a versão que a decidiu.
    versao: Mapped[int] = mapped_column(Integer, nullable=False)
    regras: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)

    __table_args__ = (UniqueConstraint("tenant_id", name="uq_regras_documento_tenant"),)


class Venda(Base, MixinId, MixinTimestamps):
    """Uma venda recebida. Única por `(tenant, referencia)`; a referência é também a do documento."""

    __tablename__ = "vendas"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    referencia: Mapped[str] = mapped_column(String(32), nullable=False)
    #: sha256 do corpo canônico. Mesmo hash = mesma venda.
    hash_pedido: Mapped[str] = mapped_column(String(64), nullable=False)
    #: `aguardando_gatilho`, `sem_regra` ou `documento_solicitado`.
    estado: Mapped[str] = mapped_column(String(30), nullable=False)
    corpo: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    #: `nfe`, `nfce` ou `nfse`, quando uma regra decidiu.
    modelo: Mapped[str | None] = mapped_column(String(10))
    gatilho: Mapped[str | None] = mapped_column(String(30))
    #: Cópia da regra que decidiu (com a posição na lista) e a versão da lista: a decisão fica explicável
    #: mesmo depois de as regras mudarem.
    regra: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    regras_versao: Mapped[int | None] = mapped_column(Integer)
    pagamento_confirmado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("tenant_id", "referencia", name="uq_vendas_tenant_referencia"),
    )
