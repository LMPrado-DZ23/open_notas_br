"""Documento fiscal recebido (ou tomado), um por chave: o que o consumidor lista, consulta e manifesta.

A distribuição grava **por NSU** (`dfe_distribuicao_documentos`: cada `docZip` como veio). Isso não basta para o
consumidor: a mesma NF-e chega primeiro como resumo (`resNFe`) e, depois da ciência, como nota inteira
(`nfeProc`, outro NSU); o cancelamento chega como evento (`resEvento`/`procEventoNFe`, outro NSU). Esta tabela é
a visão **por documento**: uma linha por chave no escopo `tenant + modelo + interessado + ambiente`, que o
resumo cria e a nota completa ou o evento **atualizam** — nunca uma segunda linha para a mesma chave.

Desenhada para os quatro tipos do bloco "Recebidas e tomadas" entrarem sem migration destrutiva:

- `modelo` aceita `nfe`, `cte`, `mdfe` e `nfse` desde já; só a NF-e tem caminho de gravação hoje;
- `direcao` separa `recebido` (NF-e, CT-e, MDF-e) de `tomado` (NFS-e via ADN);
- `chave` tem 50 posições: a da NF-e/CT-e/MDF-e tem 44, a da NFS-e nacional tem 50;
- `nsu` é o **último NSU que alterou a linha** (resumo, nota completa ou evento): ordenar por ele faz a listagem
  por cursor devolver de novo o documento que mudou.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps
from app.db.models.distribuicao_dfe import CHECK_INTERESSADO, _tipo_padrao

MODELOS = ("nfe", "cte", "mdfe", "nfse")
DIRECOES = ("recebido", "tomado")
TIPOS = ("resumo", "completo")
SITUACOES = ("autorizada", "denegada", "cancelada")
MANIFESTACOES = ("ciencia", "confirmacao", "desconhecimento", "nao_realizada")


def _em(valores: tuple[str, ...]) -> str:
    return ", ".join(f"'{valor}'" for valor in valores)


class DocumentoRecebido(Base, MixinId, MixinTimestamps):
    """Uma chave recebida por um interessado do tenant num ambiente."""

    __tablename__ = "documentos_recebidos"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    modelo: Mapped[str] = mapped_column(String(8), nullable=False)
    direcao: Mapped[str] = mapped_column(String(8), nullable=False)
    #: CNPJ (ou CPF) do interessado que recebeu o documento na distribuição.
    cnpj: Mapped[str] = mapped_column(String(14), nullable=False)
    #: Tipo do interessado (migration 0072): `CPF` e `CNPJ` de mesmos dígitos são interessados diferentes.
    tipo_interessado: Mapped[str] = mapped_column(
        String(4), nullable=False, default=_tipo_padrao, server_default="CNPJ"
    )
    ambiente: Mapped[str] = mapped_column(String(1), nullable=False)
    chave: Mapped[str] = mapped_column(String(50), nullable=False)
    nsu: Mapped[str] = mapped_column(String(15), nullable=False)
    tipo: Mapped[str] = mapped_column(String(10), nullable=False)
    situacao: Mapped[str] = mapped_column(String(12), nullable=False)
    emitente_documento: Mapped[str | None] = mapped_column(String(14))
    emitente_nome: Mapped[str | None] = mapped_column(String(60))
    emissao: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valor: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    protocolo: Mapped[str | None] = mapped_column(String(15))
    autorizado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    manifestacao: Mapped[str | None] = mapped_column(String(16))
    manifestacao_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    xml_resumo: Mapped[str | None] = mapped_column(Text)
    xml_completo: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "modelo",
            "tipo_interessado",
            "cnpj",
            "ambiente",
            "chave",
            name="uq_documentos_recebidos_escopo_chave",
        ),
        CheckConstraint(CHECK_INTERESSADO, name="interessado"),
        Index("ix_documentos_recebidos_tenant_nsu", "tenant_id", "modelo", "nsu", "id"),
        Index("ix_documentos_recebidos_tenant_emissao", "tenant_id", "modelo", "emissao"),
        Index("ix_documentos_recebidos_tenant_chave", "tenant_id", "chave"),
        CheckConstraint(f"modelo IN ({_em(MODELOS)})", name="modelo"),
        CheckConstraint(f"direcao IN ({_em(DIRECOES)})", name="direcao"),
        CheckConstraint("ambiente IN ('1','2')", name="ambiente"),
        CheckConstraint(f"tipo IN ({_em(TIPOS)})", name="tipo"),
        CheckConstraint(f"situacao IN ({_em(SITUACOES)})", name="situacao"),
        CheckConstraint(
            f"manifestacao IS NULL OR manifestacao IN ({_em(MANIFESTACOES)})",
            name="manifestacao",
        ),
        CheckConstraint(
            "(tipo = 'resumo' AND xml_resumo IS NOT NULL) OR "
            "(tipo = 'completo' AND xml_completo IS NOT NULL)",
            name="conteudo",
        ),
    )


__all__ = [
    "DIRECOES",
    "MANIFESTACOES",
    "MODELOS",
    "SITUACOES",
    "TIPOS",
    "DocumentoRecebido",
]
