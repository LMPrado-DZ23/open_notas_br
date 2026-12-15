"""Numeração da DC-e (modelo 99) — migration 0055.

Um contador por tenant, **CNPJ de quem assina**, série e ambiente. A chave da DC-e leva o CNPJ do marketplace, da
transportadora ou do usuário emitente na emissão própria (NT 2024.001 §3.1), e a duplicidade do autorizador é por
modelo, UF, CNPJ, série, número, `tpEmis`, `tpEmit` e site (Anexo I, B06-10/B06-20): duas filiais com séries
independentes não dividem a sequência, e homologação não consome número de produção. Tabela própria (não a da NFCom)
para os lotes paralelos não disputarem o mesmo CHECK de modelo.
"""

from __future__ import annotations

import uuid

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps


class NumeracaoDCe(Base, MixinId, MixinTimestamps):
    __tablename__ = "numeracao_dce"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "cnpj", "serie", "tp_amb", name="uq_numeracao_dce_identidade"
        ),
        CheckConstraint("tp_amb IN ('1','2')", name="tp_amb"),
        # NT 2024.001 §8.1 (P12-44): na chave com CNPJ a série vai de 0 a 909.
        CheckConstraint("serie BETWEEN 0 AND 909", name="serie"),
        CheckConstraint("cnpj ~ '^[0-9]{14}$'", name="cnpj"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    cnpj: Mapped[str] = mapped_column(String(14), nullable=False)
    serie: Mapped[int] = mapped_column(Integer, nullable=False)
    #: `tpAmb`: 1 produção, 2 homologação.
    tp_amb: Mapped[str] = mapped_column(String(1), nullable=False)
    proximo_numero: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("1")
    )


__all__ = ["NumeracaoDCe"]
