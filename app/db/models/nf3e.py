"""Numeração da NF3e por identidade fiscal, série e ambiente (migration 0050).

Tabela própria, e não `numeracao_nfe`: aquela conta por `tenant + série + modelo`, e a numeração da NF3e é do
emitente (CNPJ) e do ambiente — a chave de acesso leva o CNPJ, e a consulta do autorizador procura a nota por
"CNPJ Emit, Modelo, Série, Nro" (MOC NF3e 1.00a, Visão Geral §4.5, regra I06). Dois CNPJ do mesmo tenant não
dividem sequência, e homologação não consome número de produção. O modelo (66) é o da tabela.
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


class NumeracaoNF3e(Base, MixinId, MixinTimestamps):
    """Próximo número livre por (tenant, CNPJ do emitente, série, `tpAmb`)."""

    __tablename__ = "numeracao_nf3e"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "cnpj", "serie", "tp_amb", name="uq_numeracao_nf3e_identidade"
        ),
        CheckConstraint("tp_amb IN ('1','2')", name="tp_amb"),
        CheckConstraint("serie BETWEEN 0 AND 999", name="serie"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    cnpj: Mapped[str] = mapped_column(String(14), nullable=False)
    serie: Mapped[int] = mapped_column(Integer, nullable=False)
    tp_amb: Mapped[str] = mapped_column(String(1), nullable=False)
    proximo_numero: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("1")
    )
