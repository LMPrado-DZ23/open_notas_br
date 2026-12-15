"""Integra Contador (ADR 0018): credencial do contrato com o Serpro e operações com efeito na Receita.

**Credencial.** Consumer key e secret ficam **selados** juntos (AES-256-GCM pelo cofre do serviço, AAD = tenant +
CNPJ do contratante): o blob copiado para outro tenant, ou com outro contratante, não abre. Só o CNPJ do contratante
fica em claro, porque a rota de configuração o devolve.

**Operação.** Uma linha por declaração ou guia pedida, única por `(tenant, chave de idempotência)` e gravada
**antes** da chamada: reprocesso não transmite duas vezes, e resposta perdida deixa a linha `indeterminada`, que
só sai desse estado pela consulta à Receita (`reconciliar`), nunca por novo envio. `antes` guarda os números de
declaração e de DAS que a Receita já tinha para o período — é o que permite, depois, reconhecer o que esta operação
criou. `resposta` é o corpo como chegou (prova), com o sha256 dos bytes.

**Limites e uso (D37).** O dono fixa, por tenant, o teto de requisições e o orçamento por janela (dia ou mês); o uso
é contado por janela **antes** de cada pedido ao gateway, numa transação própria, e o custo de pedido que o Serpro
não bilhetou é devolvido. O custo é estimado pelo preço da faixa mais cara da Loja (teto, não fatura).

**Token do procurador.** O token do Autentica Procurador fica selado (mesmo cofre, AAD = tenant + procurador) até a
meia-noite do dia seguinte que o Serpro informar; o XML assinado e o certificado do procurador nunca são guardados.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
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
    #: Procurador em nome de quem a operação foi feita (Autentica Procurador); `None` = o próprio contratante.
    autor: Mapped[str | None] = mapped_column(String(14))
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


class LimiteIntegraContador(Base, MixinId, MixinTimestamps):
    __tablename__ = "integra_contador_limites"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    #: `dia` ou `mes` (calendário de Brasília).
    janela: Mapped[str] = mapped_column(String(3), nullable=False)
    teto_requisicoes: Mapped[int] = mapped_column(Integer, nullable=False)
    orcamento_centavos: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Percentual do teto ou do orçamento a partir do qual a resposta traz o aviso de consumo.
    aviso_percentual: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_integra_contador_limites_tenant"),
        CheckConstraint("janela in ('dia', 'mes')", name="janela_valida"),
        CheckConstraint("teto_requisicoes >= 0", name="teto_nao_negativo"),
        CheckConstraint("orcamento_centavos >= 0", name="orcamento_nao_negativo"),
        CheckConstraint("aviso_percentual between 1 and 100", name="aviso_percentual_valido"),
    )


class UsoIntegraContador(Base, MixinId):
    __tablename__ = "integra_contador_uso"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    #: Primeiro dia da janela (o próprio dia, ou o dia 1 do mês).
    inicio: Mapped[date] = mapped_column(Date, nullable=False)
    requisicoes: Mapped[int] = mapped_column(Integer, nullable=False)
    custo_centavos: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "inicio", name="uq_integra_contador_uso_janela"),
    )


class ProcuradorIntegraContador(Base, MixinId, MixinTimestamps):
    __tablename__ = "integra_contador_procuradores"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    procurador: Mapped[str] = mapped_column(String(14), nullable=False)
    token_selado: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    expira_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "procurador", name="uq_integra_contador_procuradores_procurador"
        ),
    )

    def __repr__(self) -> str:
        """Nunca o token."""
        return f"<ProcuradorIntegraContador {self.tenant_id}/{self.procurador}>"
