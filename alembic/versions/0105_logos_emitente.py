"""Logotipo do emitente por tenant e documento

Tabela nova, sem tocar no que existe. Descer apaga as logos: são só visuais e o cliente reenvia (o `GET` passa a
responder `tem_logo: false`).

Revision ID: 0105
Revises: 0097
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0105"
down_revision: str | None = "0097"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "logos_emitente",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("documento", sa.String(14), nullable=False),
        sa.Column("imagem", sa.LargeBinary(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("formato", sa.String(4), nullable=False),
        sa.Column("largura", sa.Integer(), nullable=False),
        sa.Column("altura", sa.Integer(), nullable=False),
        sa.Column("bytes_recebidos", sa.Integer(), nullable=False),
        sa.Column("referencia", sa.String(120), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "documento", name="uq_logos_emitente_tenant_documento"),
    )


def downgrade() -> None:
    op.drop_table("logos_emitente")
