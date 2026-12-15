"""Integra Contador (ADR 0018): credencial do contrato com o Serpro e operações com efeito na Receita.

**Credencial.** Consumer key e secret ficam **selados** juntos (AES-256-GCM pelo cofre do serviço, AAD = tenant +
CNPJ do contratante): o blob copiado para outro tenant, ou com outro contratante, não abre. Só o CNPJ do contratante
fica em claro, porque a rota de configuração o devolve.

**Operação.** Uma linha por declaração ou guia pedida, única por `(tenant, chave de idempotência)` e gravada
**antes** da chamada: reprocesso não transmite duas vezes, e resposta perdida deixa a linha `indeterminada`, que
só sai desse estado pela consulta à Receita (`reconciliar`), nunca por novo envio. `antes` guarda os números de
declaração e de DAS que a Receita já tinha para o período — é o que permite, depois, reconhecer o que esta operação
criou. `resposta` é o corpo como chegou (prova), com o sha256 dos bytes.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps


class CredencialIntegraContador(Base, MixinId, MixinTimestamps):
    __tablename__ = "integra_contador_credenciais"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    contratante_cnpj: Mapped[str] = mapped_column(String(14), nullable=False)
    credencial_selada: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    __table_args__ = (UniqueConstraint("tenant_id", name="uq_integra_contador_credenciais_tenant"),)

    def __repr__(self) -> str:
        """Nunca a credencial: só de quem é."""
        return f"<CredencialIntegraContador {self.tenant_id}/{self.contratante_cnpj}>"


class OperacaoIntegraContador(Base, MixinId, MixinTimestamps):
    __tablename__ = "integra_contador_operacoes"

    #: `RESTRICT`: a prova de declaração ou guia é documento fiscal com guarda legal (CTN art. 173,
    #: `app/fiscal/retencao.py`, que não elimina nada sozinho); apagar o tenant não a leva junto.
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    chave_idempotencia: Mapped[str] = mapped_column(String(120), nullable=False)
    hash_pedido: Mapped[str] = mapped_column(String(64), nullable=False)
    ambiente: Mapped[str] = mapped_column(String(10), nullable=False)
    id_servico: Mapped[str] = mapped_column(String(30), nullable=False)
    contribuinte: Mapped[str] = mapped_column(String(14), nullable=False)
    periodo_apuracao: Mapped[str | None] = mapped_column(String(6))
    #: `enviando`, `concluida`, `recusada`, `nao_enviada` ou `indeterminada`.
    situacao: Mapped[str] = mapped_column(String(20), nullable=False)
    pedido: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    antes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer)
    codigo_erro: Mapped[str | None] = mapped_column(String(60))
    mensagens: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    resposta: Mapped[str | None] = mapped_column(Text)
    resposta_sha256: Mapped[str | None] = mapped_column(String(64))
    numero_declaracao: Mapped[str | None] = mapped_column(String(17))
    numero_das: Mapped[str | None] = mapped_column(String(17))
    confirmado_por: Mapped[str | None] = mapped_column(String(40))
    confirmado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    concluido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "chave_idempotencia", name="uq_integra_contador_operacoes_chave"
        ),
    )
