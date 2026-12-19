"""Numeração de documentos com chave: contador por tenant, emitente, modelo, série e ambiente."""

from __future__ import annotations

import uuid

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps
from notasbr.cadastros import PADRAO_CNPJ


class NumeracaoNFe(Base, MixinId, MixinTimestamps):
    """Contador anterior, por (tenant, série, modelo), parado desde a migration 0076: um gatilho recusa a escrita.

    A tabela fica como registro do que cada série contava e para a volta da 0076. Só o `piso` é lido.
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
    #: Primeiro número de quem ainda não tem linha em `numeracao_identidade`, na série com número sem registro (0076).
    piso: Mapped[int | None] = mapped_column(BigInteger)


class NumeracaoIdentidade(Base, MixinId, MixinTimestamps):
    """Próximo número livre por (tenant, CNPJ emitente, modelo, série, ambiente) — migration 0049.

    A numeração da NFCom (modelo 62) é da **identidade fiscal**: a chave natural do autorizador é UF, CNPJ, modelo,
    série e número (MOC NFCom 1.00a §2.1.4), e homologação e produção são bases separadas (§7.1). Um tenant com
    duas filiais não pode dividir a sequência, e um teste em homologação não pode consumir número de produção.
    `proximo_numero` é o **próximo** a usar: a reserva faz `INSERT .. 2 / ON CONFLICT + 1` e devolve `proximo - 1`.
    Todo modelo com chave de acesso de 44 posições numera aqui; NF-e, NFC-e, CT-e, CT-e OS e MDF-e, desde a 0076.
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
        # CNPJ no `TCnpj` do leiaute (`[A-Z0-9]{12}[0-9]{2}`, alfanumérico incluso); o CPF do produtor rural entra
        # como na chave, com zeros à esquerda.
        CheckConstraint("modelo IN (55, 57, 58, 62, 63, 65, 66, 67, 75, 76, 99)", name="modelo"),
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
    #: De onde veio o número inicial da linha carregada pela 0076.
    nota: Mapped[str | None] = mapped_column(Text)
