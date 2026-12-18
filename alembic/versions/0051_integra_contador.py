"""Integra Contador: credencial selada do contrato e operações com efeito na Receita

Revision ID: 0051
Revises: 0055
Create Date: 2026-12-15

Só tabelas novas e vazias (ADR 0042): nenhuma tabela existente muda, então o upgrade é seguro com qualquer volume
de dados e o código anterior continua válido durante o deploy.

1. `integra_contador_credenciais`: consumer key e secret selados, um contratante por tenant;
2. `integra_contador_operacoes`: declaração e guia, únicas por `(tenant, chave de idempotência)`, com a prova.

O downgrade **recusa** quando há dado: desfazer apagaria a prova de declarações transmitidas à Receita e o estado
de operações sem desfecho, que só a consulta resolve. Vazias, desfaz tudo.

Religada depois da 0055 (cabeça da cadeia na mescla com o DC-e, depois da 0054 e da 0052); a 0068 segue a esta e é a cabeça.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0051"
down_revision: str | None = "0055"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELAS = ("integra_contador_operacoes", "integra_contador_credenciais")


def _comuns(tabela: str, ao_apagar_tenant: str = "CASCADE") -> list[sa.SchemaItem]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f(f"fk_{tabela}_tenant_id_tenants"),
            ondelete=ao_apagar_tenant,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{tabela}")),
    ]


def upgrade() -> None:
    op.create_table(
        "integra_contador_credenciais",
        *_comuns("integra_contador_credenciais"),
        sa.Column("contratante_cnpj", sa.String(length=14), nullable=False),
        sa.Column("credencial_selada", sa.LargeBinary(), nullable=False),
        sa.UniqueConstraint("tenant_id", name="uq_integra_contador_credenciais_tenant"),
    )
    op.create_table(
        "integra_contador_operacoes",
        # A prova não vai embora com o tenant: guarda fiscal (CTN art. 173), ADR 0042.
        *_comuns("integra_contador_operacoes", "RESTRICT"),
        sa.Column("chave_idempotencia", sa.String(length=120), nullable=False),
        sa.Column("hash_pedido", sa.String(length=64), nullable=False),
        sa.Column("ambiente", sa.String(length=10), nullable=False),
        sa.Column("id_servico", sa.String(length=30), nullable=False),
        sa.Column("contribuinte", sa.String(length=14), nullable=False),
        sa.Column("periodo_apuracao", sa.String(length=6), nullable=True),
        sa.Column("situacao", sa.String(length=20), nullable=False),
        sa.Column("pedido", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("antes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("codigo_erro", sa.String(length=60), nullable=True),
        sa.Column("mensagens", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("resposta", sa.Text(), nullable=True),
        sa.Column("resposta_sha256", sa.String(length=64), nullable=True),
        sa.Column("numero_declaracao", sa.String(length=17), nullable=True),
        sa.Column("numero_das", sa.String(length=17), nullable=True),
        sa.Column("confirmado_por", sa.String(length=40), nullable=True),
        sa.Column("confirmado_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("concluido_em", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "tenant_id", "chave_idempotencia", name="uq_integra_contador_operacoes_chave"
        ),
    )


def downgrade() -> None:
    conexao = op.get_bind()
    com_dado = [
        tabela
        for tabela in TABELAS
        if conexao.execute(sa.text(f"select count(*) from {tabela}")).scalar_one()
    ]
    if com_dado:
        raise RuntimeError(
            "downgrade da 0051 recusado: há dado em "
            + ", ".join(com_dado)
            + "; desfazer apagaria a prova de declarações transmitidas e a credencial do Serpro sem rastro"
        )
    for tabela in TABELAS:
        op.drop_table(tabela)
