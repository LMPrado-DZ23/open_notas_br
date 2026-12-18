"""Numeração de documentos com chave: contador por `tenant + série + modelo`.

A chave é composta porque a SEFAZ controla faixa por série/modelo — duas séries do mesmo emitente não
compartilham sequência, e misturar produziria duplicidade (cStat 204/539) ou buraco injustificável.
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
from notasbr.cadastros import PADRAO_CNPJ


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


class NumeracaoIdentidade(Base, MixinId, MixinTimestamps):
    """Próximo número livre por (tenant, CNPJ emitente, modelo, série, ambiente) — migration 0049.

    A numeração da NFCom (modelo 62) é da **identidade fiscal**: a chave natural do autorizador é UF, CNPJ, modelo,
    série e número (MOC NFCom 1.00a §2.1.4), e homologação e produção são bases separadas (§7.1). Um tenant com
    duas filiais não pode dividir a sequência, e um teste em homologação não pode consumir número de produção.
    Mesma reserva atômica da `NumeracaoNFe` (`INSERT .. 2 / ON CONFLICT + 1`), com a chave completa.
    """

    __tablename__ = "numeracao_identidade"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "cnpj_emitente",
            "modelo",
            "serie",
            "ambiente",
            name="uq_numeracao_identidade_chave",
        ),
        CheckConstraint("ambiente IN ('1','2')", name="ambiente"),
        # Só modelos com motor próprio que numeram por identidade (NFCom 62, BP-e 63, NF3e 66, NFAg 75, NFGás 76, DC-e 99) e CNPJ no
        # `TCnpj` do leiaute (`[A-Z0-9]{12}[0-9]{2}`, alfanumérico incluso).
        CheckConstraint("modelo IN (62, 63, 66, 75, 76, 99)", name="modelo"),
        CheckConstraint(f"cnpj_emitente ~ '^{PADRAO_CNPJ}$'", name="cnpj_emitente"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    cnpj_emitente: Mapped[str] = mapped_column(String(14), nullable=False)
    modelo: Mapped[int] = mapped_column(Integer, nullable=False)
    serie: Mapped[int] = mapped_column(Integer, nullable=False)
    #: `tpAmb`: 1 produção, 2 homologação.
    ambiente: Mapped[str] = mapped_column(String(1), nullable=False)
    proximo_numero: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("1")
    )
