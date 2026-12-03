"""Manifestações do destinatário (`nfe_manifestacoes`)

Revision ID: 0021
Revises: 0020

Tabela própria em vez de `nfe_eventos`: em `nfe_eventos`, `fiscal_document_id` é **NOT NULL** e aponta para
documento emitido por nós. Manifestação é sobre nota **recebida** — criar documento falso para caber ali seria
mentir sobre a origem.

Reversível: o `downgrade` remove tabela e índice.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "nfe_manifestacoes",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("chave", sa.String(length=44), nullable=False),
        sa.Column("tipo_evento", sa.String(length=6), nullable=False),
        sa.Column("sequencia", sa.Integer(), nullable=False),
        sa.Column("ambiente", sa.String(length=1), nullable=False),
        sa.Column("cstat", sa.String(length=4), nullable=False),
        sa.Column("motivo", sa.Text(), nullable=True),
        sa.Column("protocolo", sa.String(length=20), nullable=True),
        sa.Column("xml_evento", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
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
            name=op.f("fk_nfe_manifestacoes_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_nfe_manifestacoes")),
        sa.UniqueConstraint(
            "tenant_id", "chave", "tipo_evento", "sequencia", name="uq_nfe_manifestacoes_evento"
        ),
    )
    op.create_index(
        "ix_nfe_manifestacoes_tenant_chave",
        "nfe_manifestacoes",
        ["tenant_id", "chave"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_nfe_manifestacoes_tenant_chave", table_name="nfe_manifestacoes")
    op.drop_table("nfe_manifestacoes")
