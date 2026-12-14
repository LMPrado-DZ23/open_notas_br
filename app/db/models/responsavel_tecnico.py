"""Responsável técnico (`infRespTec`, NT 2018.005) e CSRT por UF (V7 §10.10).

Os dados de contato vão em todo documento do tenant quando configurados. O CSRT é segredo da software house:
fica **selado** (AES-256-GCM pelo cofre do serviço, AAD = tenant + UF + `idCSRT`) e nunca volta em resposta.
"""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, LargeBinary, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps


class ResponsavelTecnicoTenant(Base, MixinId, MixinTimestamps):
    """Grupo ZD do leiaute: CNPJ, contato, e-mail e telefone de quem responde pelo sistema emissor."""

    __tablename__ = "responsaveis_tecnicos"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    cnpj: Mapped[str] = mapped_column(String(14), nullable=False)
    contato: Mapped[str] = mapped_column(String(60), nullable=False)
    email: Mapped[str] = mapped_column(String(60), nullable=False)
    fone: Mapped[str] = mapped_column(String(14), nullable=False)

    __table_args__ = (UniqueConstraint("tenant_id", name="uq_responsaveis_tecnicos_tenant"),)


class CsrtTenant(Base, MixinId, MixinTimestamps):
    """Um CSRT por `(tenant, uf, idCSRT)`; no máximo 5 por UF (NT 2018.005 §2.2)."""

    __tablename__ = "csrt_tenant"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    uf: Mapped[str] = mapped_column(String(2), nullable=False)
    id_csrt: Mapped[str] = mapped_column(String(2), nullable=False)
    csrt_selado: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    __table_args__ = (UniqueConstraint("tenant_id", "uf", "id_csrt", name="uq_csrt_tenant_uf_id"),)

    def __repr__(self) -> str:
        """Nunca o CSRT: só onde ele está."""
        return f"<CsrtTenant {self.tenant_id}/{self.uf}/{self.id_csrt}>"
