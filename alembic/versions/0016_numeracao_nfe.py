"""Numeração de NF-e por tenant + série + modelo.

Revision ID: 0016
Revises: 0015

Motivo (F1): a NF-e precisa reservar número antes de transmitir, e a numeração da SEFAZ é por **série e
modelo**. Sem contador no banco, duas emissões concorrentes leem o mesmo `max()` e tentam o mesmo número —
a SEFAZ rejeita com 204/539 (duplicidade) e o emitente fica com buraco na sequência.

A reserva é uma instrução (`INSERT ... ON CONFLICT DO UPDATE ... RETURNING`), não `SELECT` seguido de
`UPDATE`: a primeira abre a janela de corrida, a segunda fecha. Ver `app/nfe/numeracao.py`.

O contador guarda o **próximo** número livre; a primeira emissão recebe 1.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "numeracao_nfe",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("serie", sa.Integer(), nullable=False),
        sa.Column("modelo", sa.Integer(), nullable=False),
        sa.Column("proximo_numero", sa.BigInteger(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_numeracao_nfe"),
        sa.UniqueConstraint(
            "tenant_id", "serie", "modelo", name="uq_numeracao_nfe_tenant_serie_modelo"
        ),
    )
    op.create_index("ix_numeracao_nfe_tenant_id", "numeracao_nfe", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_numeracao_nfe_tenant_id", table_name="numeracao_nfe")
    op.drop_table("numeracao_nfe")
