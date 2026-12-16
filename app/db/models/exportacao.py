"""Exportação de XML em lote (V7 §10.9, ADR 0025): pedido, itens (o manifesto) e o ZIP guardado em partes.

- `exportacoes`: o pedido (filtros, quem pediu, estado, progresso, trava de processamento, arquivo pronto);
- `exportacao_itens`: um registro por XML candidato, gravado na coleta e completado na montagem (situação, nome no
  ZIP, SHA-256 e tamanho). É a fonte do `manifesto.json` e o ponto de retomada da coleta;
- `exportacao_partes`: o ZIP, em partes de tamanho fixo, na ordem. Não há blob store no motor (ADR 0015, item 10):
  o arquivo fica no PostgreSQL, como o XML fiscal de onde ele sai, e é apagado ao expirar. O XML fiscal nunca é
  apagado nem alterado aqui; só a cópia exportada.

Toda tabela leva `tenant_id`: o isolamento é filtrado no SQL, e a foto de segurança (`tests/test_seguranca_bola.py`)
enxerga as três.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps
from app.db.models.consumidor import consumidor_de_origem

#: Estados do pedido. `pendente` e `processando` são os **ativos** (contam no limite por tenant e na repetição).
ESTADOS = ("pendente", "processando", "concluida", "falhou", "cancelada", "expirada")
ESTADOS_ATIVOS = ("pendente", "processando")
#: Etapa do processamento: `coleta` lista os candidatos (retoma do cursor), `montagem` escreve o ZIP.
ETAPAS = ("coleta", "montagem", "fim")


def _em(valores: tuple[str, ...]) -> str:
    return ", ".join(f"'{valor}'" for valor in valores)


class Exportacao(Base, MixinId, MixinTimestamps):
    """Pedido de exportação de um tenant, feito pelo dono ou por um acesso delegado (vínculo)."""

    __tablename__ = "exportacoes"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    #: Consumidor que pediu (dono ou vinculado): o worker o restaura no contexto (trilha e log).
    consumidor_id: Mapped[uuid.UUID | None] = consumidor_de_origem()
    #: Vínculo que pediu; nulo = a chave do próprio tenant. Um vinculado só enxerga o que o vínculo **dele** pediu.
    vinculo_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("vinculos_consumidor.id", ondelete="CASCADE")
    )
    #: Prefixo da credencial que pediu (o `ator` da trilha), nunca a chave.
    solicitante: Mapped[str] = mapped_column(String(16), nullable=False)

    inicio: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fim: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    documentos: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    direcoes: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    situacoes: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    incluir_eventos: Mapped[bool] = mapped_column(Boolean, nullable=False)
    #: SHA-256 do pedido canônico: dois pedidos iguais do mesmo solicitante são o mesmo pedido.
    hash_pedido: Mapped[str] = mapped_column(String(64), nullable=False)

    estado: Mapped[str] = mapped_column(String(12), nullable=False, server_default="pendente")
    etapa: Mapped[str] = mapped_column(String(10), nullable=False, server_default="coleta")
    #: Documento criado depois disto não entra: a coleta tem um corte fixo, gravado na criação.
    corte_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: Ponto de retomada da coleta: `{"fonte": ..., "ultimo": [criado_em, id]}`.
    cursor: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    total_itens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    itens_processados: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    tentativas: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    #: Trava de processamento (fencing): só o processador que a detém grava; vencida, outro worker retoma.
    processador: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    travada_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    erro: Mapped[str | None] = mapped_column(Text)

    arquivo_bytes: Mapped[int | None] = mapped_column(BigInteger)
    arquivo_sha256: Mapped[str | None] = mapped_column(String(64))
    partes: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    #: Contagem do manifesto por situação e tipo (`{"autorizado": 3, ...}`), conferível com o ZIP.
    contagem: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    concluida_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expira_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(f"estado IN ({_em(ESTADOS)})", name="estado"),
        CheckConstraint(f"etapa IN ({_em(ETAPAS)})", name="etapa"),
        CheckConstraint("fim >= inicio", name="periodo"),
        # Repetição idempotente sob concorrência: um pedido ativo ou pronto por solicitante e conteúdo.
        Index(
            "uq_exportacoes_pedido_vigente",
            "tenant_id",
            "vinculo_id",
            "hash_pedido",
            unique=True,
            postgresql_where=text("estado IN ('pendente', 'processando', 'concluida')"),
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_exportacoes_tenant_created", "tenant_id", "created_at"),
        Index(
            "ix_exportacoes_fila",
            "created_at",
            postgresql_where=text("estado IN ('pendente', 'processando')"),
        ),
        Index("ix_exportacoes_vinculo", "vinculo_id"),
    )


class ExportacaoItem(Base, MixinId):
    """Um XML candidato da exportação: documento (emitido ou recebido) ou evento dele."""

    __tablename__ = "exportacao_itens"

    exportacao_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exportacoes.id", ondelete="CASCADE"), nullable=False
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    ordem: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Tabela de onde o XML sai e a linha dela.
    origem: Mapped[str] = mapped_column(String(40), nullable=False)
    origem_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    #: Coluna de XML lida (`xml_autorizado`, `proc_evento`...): mais de um XML pode sair da mesma linha.
    coluna: Mapped[str] = mapped_column(String(20), nullable=False)
    #: `documento` ou `evento`.
    tipo: Mapped[str] = mapped_column(String(10), nullable=False)
    documento: Mapped[str] = mapped_column(String(8), nullable=False)
    direcao: Mapped[str] = mapped_column(String(10), nullable=False)
    chave: Mapped[str | None] = mapped_column(String(60))
    #: Código oficial do evento (`110111`...) ou o tipo do evento da NFS-e, quando `tipo = evento`.
    evento: Mapped[str | None] = mapped_column(String(30))
    #: Preenchidos na montagem.
    situacao: Mapped[str | None] = mapped_column(String(12))
    cstat: Mapped[str | None] = mapped_column(String(4))
    incluido: Mapped[bool | None] = mapped_column(Boolean)
    nome: Mapped[str | None] = mapped_column(String(160))
    sha256: Mapped[str | None] = mapped_column(String(64))
    tamanho: Mapped[int | None] = mapped_column(BigInteger)

    __table_args__ = (
        UniqueConstraint("exportacao_id", "ordem", name="uq_exportacao_itens_ordem"),
        # A coleta repetida (retomada) não duplica item: `ON CONFLICT DO NOTHING` nesta chave.
        UniqueConstraint(
            "exportacao_id", "origem", "origem_id", "coluna", name="uq_exportacao_itens_origem"
        ),
        CheckConstraint("tipo IN ('documento', 'evento')", name="tipo"),
        CheckConstraint("direcao IN ('emitidos', 'recebidos')", name="direcao"),
        Index("ix_exportacao_itens_tenant", "tenant_id"),
    )


class ExportacaoParte(Base, MixinId):
    """Parte do ZIP pronto, na ordem (`numero` 0, 1, 2...)."""

    __tablename__ = "exportacao_partes"

    exportacao_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("exportacoes.id", ondelete="CASCADE"), nullable=False
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    numero: Mapped[int] = mapped_column(Integer, nullable=False)
    dados: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    __table_args__ = (
        UniqueConstraint("exportacao_id", "numero", name="uq_exportacao_partes_numero"),
        Index("ix_exportacao_partes_tenant", "tenant_id"),
    )


__all__ = [
    "ESTADOS",
    "ESTADOS_ATIVOS",
    "ETAPAS",
    "Exportacao",
    "ExportacaoItem",
    "ExportacaoParte",
]
