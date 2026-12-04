"""Numeração de documentos com chave: contador por `tenant + série + modelo`.

A chave é composta porque a SEFAZ controla faixa por série/modelo — duas séries do mesmo emitente não
compartilham sequência, e misturar produziria duplicidade (cStat 204/539) ou buraco injustificável.
"""

from __future__ import annotations

import uuid

from sqlalchemy import BigInteger, ForeignKey, Integer, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps


class NumeracaoNFe(Base, MixinId, MixinTimestamps):
    """Próximo número livre por (tenant, série, modelo).

    O nome da classe/tabela é legado da migration 0016; a coluna `modelo` permite
    reutilizar o contador para NF-e, NFC-e, CT-e e MDF-e sem compartilhar séries.

    `proximo_numero` guarda o **próximo** a usar: a reserva faz `INSERT .. 2 / ON CONFLICT + 1` e devolve
    `proximo - 1`, então o primeiro documento recebe 1.
    """

    __tablename__ = "numeracao_nfe"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "serie",
            "modelo",
            name="uq_numeracao_nfe_tenant_serie_modelo",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    serie: Mapped[int] = mapped_column(Integer, nullable=False)
    modelo: Mapped[int] = mapped_column(Integer, nullable=False)
    # `server_default` igual ao da migration (0016): sem isso `alembic check` acusa drift de default.
    proximo_numero: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("1")
    )
