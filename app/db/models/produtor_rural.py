"""Emitente pessoa física (produtor rural com IE) cadastrado no tenant, um por série (migration 0071).

NT 2018.001 v1.10, 3.2: o CPF com vários estabelecimentos rurais (várias IE) usa uma série por estabelecimento, na
faixa 920-969, e a numeração é sequencial por CPF. Como o contador do motor é por `(tenant, série, modelo)`, amarrar
cada série a **um** CPF/IE dentro do tenant faz o contador ser, de fato, por CPF e IE: dois CPF do mesmo tenant
nunca dividem série, e o CNPJ (série 000-889) nunca cai nessa faixa.

Isolamento: a linha é do tenant. Dois tenants com o mesmo CPF têm cadastros, contadores e documentos separados.
"""

from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps


class ProdutorRural(Base, MixinId, MixinTimestamps):
    __tablename__ = "produtores_rurais"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    serie: Mapped[int] = mapped_column(Integer, nullable=False)
    cpf: Mapped[str] = mapped_column(String(11), nullable=False)
    uf: Mapped[str] = mapped_column(String(2), nullable=False)
    ie: Mapped[str] = mapped_column(String(14), nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "serie", name="uq_produtores_rurais_tenant_serie"),
        CheckConstraint("serie >= 920 AND serie <= 969", name="serie"),
        CheckConstraint("cpf ~ '^[0-9]{11}$'", name="cpf"),
    )

    def __repr__(self) -> str:
        """Sem o CPF: o objeto pode cair num log."""
        return f"<ProdutorRural {self.tenant_id}/{self.serie}>"
