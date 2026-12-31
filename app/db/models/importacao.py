"""Importação em lote da NFS-e do contrato v2: o arquivo pedido (`importacoes`) e as linhas (`importacao_linhas`).

O arquivo enviado não é guardado: ficam o SHA-256 dele e as células de cada linha, que são o que a emissão usa e o que
volta no CSV das recusadas. As células são dado pessoal do tomador e são apagadas (`celulas` nula) quando a prévia vence
sem confirmação ou quando passa o prazo de guarda da concluída; o documento fiscal não é tocado.

A nota em si não mora aqui: a linha aponta para `documentos_v2` pela `referencia`, e o estado dela é sempre lido de lá.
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
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps
from app.db.models.consumidor import consumidor_de_origem

#: `previa` espera a confirmação; `confirmada` está em emissão pelo worker; `expirada` venceu sem confirmação ou foi descartada.
ESTADOS = ("previa", "confirmada", "concluida", "expirada")
ESTADOS_ABERTOS = ("previa", "confirmada")
#: `recusada` e `valida` são da prévia; `na_fila`, `enviada` e `nao_emitida`, da emissão. `enviada` tem documento v2.
SITUACOES = ("recusada", "valida", "na_fila", "enviada", "nao_emitida")


def _em(valores: tuple[str, ...]) -> str:
    return ", ".join(f"'{valor}'" for valor in valores)


class Importacao(Base, MixinId, MixinTimestamps):
    __tablename__ = "importacoes"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    #: Consumidor que pediu (dono ou vinculado): o worker o restaura no contexto (cota, trilha e atribuição).
    consumidor_id: Mapped[uuid.UUID | None] = consumidor_de_origem()
    #: Vínculo que pediu; nulo = a chave do próprio tenant. Um vinculado só enxerga o que o vínculo **dele** pediu.
    vinculo_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("vinculos_consumidor.id", ondelete="CASCADE")
    )
    #: Prefixo da credencial que pediu e, sem vínculo, da que confirmou; nunca a chave.
    solicitante: Mapped[str] = mapped_column(String(16), nullable=False)

    modelo: Mapped[str] = mapped_column(String(20), nullable=False)
    ambiente: Mapped[str] = mapped_column(String(12), nullable=False)
    #: Grupo `emitente` do pedido e o município emissor (`cLocEmi`), iguais em todas as linhas.
    emitente: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    municipio: Mapped[str] = mapped_column(String(7), nullable=False)

    nome_arquivo: Mapped[str] = mapped_column(String(255), nullable=False)
    arquivo_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    formato: Mapped[str] = mapped_column(String(3), nullable=False)
    codificacao: Mapped[str] = mapped_column(String(10), nullable=False)
    separador: Mapped[str] = mapped_column(String(1), nullable=False)
    colunas: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    colunas_ignoradas: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    linhas_em_branco: Mapped[int] = mapped_column(Integer, nullable=False)

    #: SHA-256 do que a prévia mostrou; a confirmação tem de citá-lo.
    hash_previa: Mapped[str] = mapped_column(String(64), nullable=False)
    total_linhas: Mapped[int] = mapped_column(Integer, nullable=False)
    validas: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Soma do valor do serviço das linhas válidas.
    valor_total_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)

    estado: Mapped[str] = mapped_column(String(10), nullable=False, server_default="previa")
    #: Até quando a prévia pode ser confirmada; na `confirmada`, até quando as linhas esperam o envio (o cancelamento o
    #: iguala a `confirmada_em`); na concluída, até quando as células ficam guardadas.
    expira_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    concluida_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Trava de processamento: só o processador que a detém grava; vencida, outro worker retoma.
    processador: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    travada_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Espera pedida pela cota ou pela queda da autoridade.
    retomar_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Última vez que uma linha foi atendida: o rodízio entre tenants começa por quem espera há mais tempo.
    atendida_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(f"estado IN ({_em(ESTADOS)})", name="estado"),
        Index("ix_importacoes_tenant", "tenant_id", "created_at"),
        Index(
            "ix_importacoes_abertas",
            "estado",
            "tenant_id",
            postgresql_where=text(f"estado IN ({_em(ESTADOS_ABERTOS)})"),
        ),
    )


class ImportacaoLinha(Base, MixinId, MixinTimestamps):
    __tablename__ = "importacao_linhas"

    importacao_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("importacoes.id", ondelete="CASCADE"), nullable=False
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    #: Número da linha no arquivo.
    linha: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Como veio no arquivo: na linha recusada pode estar vazia ou fora do formato.
    referencia: Mapped[str | None] = mapped_column(String(64))
    situacao: Mapped[str] = mapped_column(String(12), nullable=False)
    valor_cents: Mapped[int | None] = mapped_column(BigInteger)
    #: Hash do pedido que a prévia validou, o mesmo de `documentos_v2.hash_pedido`: a emissão confere os dois.
    hash_pedido: Mapped[str | None] = mapped_column(String(64))
    #: A referência já tinha documento com o mesmo conteúdo: confirmar devolve o que existe, sem emitir de novo.
    ja_existia: Mapped[bool] = mapped_column(Boolean, nullable=False)
    celulas: Mapped[dict[str, str] | None] = mapped_column(JSONB(none_as_null=True))
    erros: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    tentativas: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))

    __table_args__ = (
        CheckConstraint(f"situacao IN ({_em(SITUACOES)})", name="situacao"),
        UniqueConstraint("importacao_id", "linha", name="uq_importacao_linhas_linha"),
        Index("ix_importacao_linhas_situacao", "importacao_id", "situacao", "linha"),
        Index("ix_importacao_linhas_tenant", "tenant_id"),
    )


__all__ = ["ESTADOS", "ESTADOS_ABERTOS", "SITUACOES", "Importacao", "ImportacaoLinha"]
