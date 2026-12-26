"""Evento de auditoria: linha imutável (C1), encadeada por HMAC (ADR 0041).

Sem `updated_at` de propósito: o que não pode ser alterado não tem "última modificação". O `DELETE` também
é recusado pelo banco — `tenant_id` usa `ON DELETE SET NULL` para o caso de a empresa ser removida, mas a
linha continua existindo com o fato registrado. A única alteração que o banco aceita é a **eliminação de dado
pessoal** (`ator`, `recurso_id`, `detalhe` e `sal` viram nulos), que não quebra a cadeia: o HMAC cobre o compromisso
desses campos, não os campos.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    SmallInteger,
    String,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId


class AuditoriaEvento(Base, MixinId):
    __tablename__ = "auditoria_eventos"

    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tenants.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: Consumidor que agiu (dono do tenant ou vinculado), resolvido na autenticação (ADR 0015). Sem FK de
    #: propósito: a linha é imutável e não pode depender do consumidor continuar existindo. `NULL` = ação sem
    #: credencial de consumidor (worker, plataforma, linhas anteriores à 0043).
    consumidor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    acao: Mapped[str] = mapped_column(String(60), nullable=False)
    recurso_tipo: Mapped[str] = mapped_column(String(40), nullable=False)
    recurso_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    #: Nulo só depois da eliminação de dado pessoal (ADR 0041); a aplicação sempre grava.
    ator: Mapped[str | None] = mapped_column(String(120), nullable=True)
    resultado: Mapped[str | None] = mapped_column(String(40), nullable=True)
    detalhe: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    # -- cadeia (ADR 0041). Nulos só nas linhas anteriores ao marco da 0064. --------------------------------
    #: Partição da cadeia: o tenant, ou o UUID nulo para evento sem tenant. Cópia imutável, não FK: o tenant
    #: removido não pode mudar a cadeia.
    cadeia_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    hash_anterior: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    versao_hash: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    #: Identificador (não a chave) da chave HMAC que assinou o elo.
    chave_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: Sal aleatório do compromisso dos campos pessoais. Apagado na eliminação: sem ele, o compromisso não
    #: permite testar palpites sobre o que foi eliminado.
    sal: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    compromisso_pessoal: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pessoais_eliminados_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        Index("ix_auditoria_eventos_consumidor", "consumidor_id", "criado_em"),
        # A trilha de um recurso (a chave do documento): `retorno_de_evento.sem_os_de_outra_origem` a lê sob a trava do evento.
        Index("ix_auditoria_eventos_tenant_recurso", "tenant_id", "recurso_id"),
        Index("ux_auditoria_eventos_cadeia_seq", "cadeia_id", "seq", unique=True),
    )


class AuditoriaCadeia(Base):
    """Cabeça de cada cadeia: último elo gravado. A trava desta linha serializa os elos de uma cadeia."""

    __tablename__ = "auditoria_cadeias"

    cadeia_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    ultimo_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    ultimo_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AuditoriaMarco(Base):
    """Marco de início da cadeia: quantas linhas sem hash existiam quando ela começou (migration 0064)."""

    __tablename__ = "auditoria_marcos"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    legado_total: Mapped[int] = mapped_column(BigInteger, nullable=False)
    legado_ultimo_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
