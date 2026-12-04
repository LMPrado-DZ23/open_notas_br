"""Procuração eletrônica: quem pode emitir em nome de quem (ADR-016).

A ADR-0005 excluía representação por procuração por falta de fonte. O Guia do Emissor Público Nacional NFS-e **v1.4**,
seção 11.1.1, documenta o contrário: concedida a procuração no Portal de Serviços da RFB, "o procurador poderá atuar
em nome do outorgante […] utilizar os serviços da NFS-e por meio das integrações via API (emissão e distribuição)".

O que este modelo guarda — e o que **não** guarda:

- guarda o **fato** da representação: outorgante, procurador, tipo de serviço, vigência, revogação e o identificador
  da concessão no portal;
- **não** guarda senha, certificado nem token: a procuração não é credencial, é autorização;
- **não** inventa fluxo de concessão: o motor **verifica** e **registra**. Conceder é ato do outorgante no portal.

`UNIQUE (tenant_id, outorgante_cnpj, procurador_cnpj, tipo)` impede a mesma procuração duplicada; revogar é
`revogada_em` preenchido, não `DELETE` — histórico de autorização não se apaga.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps


class Procuracao(Base, MixinId, MixinTimestamps):
    """Procuração eletrônica registrada para um tenant.

    `outorgante_cnpj` é quem **responde** pelo documento; `procurador_cnpj` é quem **assina** (o titular do
    certificado). Separar os dois é o coração da ADR-016.
    """

    __tablename__ = "procuracoes"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "outorgante_cnpj",
            "procurador_cnpj",
            "tipo",
            name="uq_procuracoes_tenant_partes_tipo",
        ),
        Index("ix_procuracoes_tenant_outorgante", "tenant_id", "outorgante_cnpj"),
        Index("ix_procuracoes_tenant_procurador", "tenant_id", "procurador_cnpj"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    #: CNPJ/CPF de quem concedeu (o emitente do documento). Somente dígitos.
    outorgante_cnpj: Mapped[str] = mapped_column(String(14), nullable=False)
    #: CNPJ/CPF de quem recebeu os poderes (titular do certificado que assina). Somente dígitos.
    procurador_cnpj: Mapped[str] = mapped_column(String(14), nullable=False)
    #: Serviço abrangido. Hoje `nfse_nacional`; a coluna existe para não recriar a tabela em cada documento novo.
    tipo: Mapped[str] = mapped_column(String(40), nullable=False, default="nfse_nacional")
    #: Vigência informada na concessão. `None` em `valida_ate` significa "sem prazo informado" — e é tratado como
    #: **vencida** pela verificação, porque procuração sem prazo não é prova de vigência.
    valida_de: Mapped[date | None] = mapped_column(Date, nullable=True)
    valida_ate: Mapped[date | None] = mapped_column(Date, nullable=True)
    #: Quando foi revogada (pelo outorgante ou pelo portal). Preenchido = não vale mais.
    revogada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Identificador da concessão no portal da RFB (o que o outorgante recebeu). Rastreabilidade, não segredo.
    identificador: Mapped[str | None] = mapped_column(String(120), nullable=True)
    #: Fonte oficial que fundamenta a representação, no formato `sources/manifest.yaml`.
    fonte_id: Mapped[str] = mapped_column(String(80), nullable=False)
