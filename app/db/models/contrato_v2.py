"""Registro do contrato v2: idempotência por referência e estado com prova.

O documento fiscal continua em `fiscal_documents` (XML, chave, protocolo). Esta tabela guarda o que o
contrato v2 acrescenta e que não pertence ao documento: a `referencia` do cliente, o hash canônico do pedido
(ONB-021), a ligação com a tentativa anterior (`substitui_referencia`), o ambiente explícito — inclusive
`simulacao`, que não existe no leiaute — e a sequência dos avisos de webhook.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps
from app.db.models.consumidor import consumidor_de_origem


class DocumentoV2(Base, MixinId, MixinTimestamps):
    """Uma emissão pedida pelo contrato v2. Única por `(tenant, modelo, referencia)`."""

    __tablename__ = "documentos_v2"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    #: Consumidor que pediu o documento (0045): decide se o vinculado recebe os avisos dele no webhook próprio.
    consumidor_id: Mapped[uuid.UUID | None] = consumidor_de_origem()
    modelo: Mapped[str] = mapped_column(String(20), nullable=False)
    referencia: Mapped[str] = mapped_column(String(32), nullable=False)
    #: sha256 do pedido canônico (JSON ordenado, sem espaços). Mesmo hash = mesmo pedido.
    hash_pedido: Mapped[str] = mapped_column(String(64), nullable=False)
    substitui_referencia: Mapped[str | None] = mapped_column(String(32))
    #: `simulacao`, `homologacao` ou `producao` — sempre explícito (ONB-070).
    ambiente: Mapped[str] = mapped_column(String(12), nullable=False)
    #: Vocabulário da ONB-030. `autorizado` só é gravado com prova completa (ONB-031).
    estado: Mapped[str] = mapped_column(String(30), nullable=False)
    fiscal_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("fiscal_documents.id", ondelete="SET NULL")
    )
    #: `{id, motor, arredondamento}` do cliente — guardado e devolvido, nunca interpretado (ONB-015).
    calculo: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    #: `{cStat, xMotivo}` literais da autoridade quando o desfecho não é autorização (ONB-033).
    rejeicao: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    sequencia_aviso: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "modelo", "referencia", name="uq_documentos_v2_tenant_modelo_referencia"
        ),
        Index("ix_documentos_v2_fiscal_document", "fiscal_document_id"),
        # A cadeia da venda (`app.contrato_v2.venda`).
        Index(
            "ix_documentos_v2_tenant_modelo_substitui",
            "tenant_id",
            "modelo",
            "substitui_referencia",
        ),
    )


class ReferenciaV2Removida(Base):
    """Referência cujo registro saiu de `documentos_v2` (expurgo): continua dizendo que ela já chegou.

    Quem grava é o gatilho `trg_documentos_v2_removida` (0091), para valer também para o `DELETE` feito por fora do
    serviço. Sem FK de tenant: a linha sobrevive à remoção da conta. Só ids, nenhum dado do documento.
    """

    __tablename__ = "referencias_v2_removidas"

    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    modelo: Mapped[str] = mapped_column(String(20), primary_key=True)
    referencia: Mapped[str] = mapped_column(String(32), primary_key=True)
    removida_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class InutilizacaoV2(Base, MixinId, MixinTimestamps):
    """Pedido de inutilização do contrato v2, idempotente por `(tenant, modelo, referencia)` (ONB-042).

    O protocolo e o XML ficam em `nfe_inutilizacoes` (a mesma tabela do v1); aqui fica o que o contrato v2
    acrescenta: a referência do cliente, o hash do pedido e o estado com prova.
    """

    __tablename__ = "inutilizacoes_v2"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    modelo: Mapped[str] = mapped_column(String(20), nullable=False)
    referencia: Mapped[str] = mapped_column(String(32), nullable=False)
    hash_pedido: Mapped[str] = mapped_column(String(64), nullable=False)
    ambiente: Mapped[str] = mapped_column(String(12), nullable=False)
    #: `homologada` (cStat 102 ou 563 com protocolo), `rejeitada` ou `situacao_incerta` (sem resposta).
    estado: Mapped[str] = mapped_column(String(30), nullable=False)
    nfe_inutilizacao_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("nfe_inutilizacoes.id", ondelete="SET NULL")
    )
    rejeicao: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "modelo",
            "referencia",
            name="uq_inutilizacoes_v2_tenant_modelo_referencia",
        ),
    )


class CredencialNfce(Base, MixinId, MixinTimestamps):
    """CSC e `idToken` da NFC-e por `(tenant, uf, ambiente)` (ONB-073).

    O CSC fica **selado** (AES-256-GCM pelo cofre do serviço, AAD = tenant + UF + ambiente): um blob copiado
    para outro tenant ou outra UF não abre. A API só devolve metadados (existe, `idToken`, datas).
    """

    __tablename__ = "credenciais_nfce"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    uf: Mapped[str] = mapped_column(String(2), nullable=False)
    #: `tpAmb`: 1 produção, 2 homologação.
    ambiente: Mapped[str] = mapped_column(String(1), nullable=False)
    id_token: Mapped[str] = mapped_column(String(6), nullable=False)
    csc_selado: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "uf", "ambiente", name="uq_credenciais_nfce_tenant_uf_ambiente"
        ),
    )

    def __repr__(self) -> str:  # pragma: no cover - depuração; nunca o CSC
        return f"<CredencialNfce {self.tenant_id}/{self.uf}/{self.ambiente}>"


class EventoV2(Base, MixinId):
    """Pedido de evento do contrato v2, idempotente por `(documento, idempotencia)` (ONB-040)."""

    __tablename__ = "eventos_v2"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    documento_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("documentos_v2.id", ondelete="CASCADE"), nullable=False
    )
    tipo: Mapped[str] = mapped_column(String(30), nullable=False)
    idempotencia: Mapped[str] = mapped_column(String(64), nullable=False)
    hash_pedido: Mapped[str] = mapped_column(String(64), nullable=False)
    estado: Mapped[str] = mapped_column(String(30), nullable=False)
    nfe_evento_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("nfe_eventos.id", ondelete="SET NULL")
    )
    #: SHA-256 do `detEvento` canônico que este pedido mandou: só o evento com este conteúdo o prova. Nulo em pedido de
    #: antes da coluna.
    detalhe_sha256: Mapped[str | None] = mapped_column(String(64))
    rejeicao: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "documento_id", "idempotencia", name="uq_eventos_v2_documento_idempotencia"
        ),
    )
