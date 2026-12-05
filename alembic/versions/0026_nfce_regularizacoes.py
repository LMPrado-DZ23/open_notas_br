"""fila local de regularizacao de NFC-e offline

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-05

The table stores operational intent only. It must never be interpreted as a
SEFAZ authorization without a protocol on fiscal_documents.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "nfce_regularizacoes",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("fiscal_document_id", sa.Uuid(), nullable=False),
        sa.Column("chave", sa.String(length=44), nullable=False),
        sa.Column("uf", sa.String(length=2), nullable=False),
        sa.Column(
            "ambiente",
            sa.Enum(
                "homologacao",
                "producao",
                name="ambiente_nfce_regularizacao",
                native_enum=False,
                length=32,
            ),
            server_default="homologacao",
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "processing",
                "simulated",
                "not_found",
                "rejected",
                "error",
                name="status_nfce_regularizacao",
                native_enum=False,
                length=32,
            ),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("tentativas", sa.Integer(), server_default="0", nullable=False),
        sa.Column("ultimo_cstat", sa.String(length=4), nullable=True),
        sa.Column("ultimo_motivo", sa.String(length=500), nullable=True),
        sa.Column("ultima_tentativa_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("simulada", sa.Boolean(), server_default=sa.text("false"), nullable=False),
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
            name=op.f("fk_nfce_regularizacoes_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["fiscal_document_id"],
            ["fiscal_documents.id"],
            name=op.f("fk_nfce_regularizacoes_fiscal_document_id_fiscal_documents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_nfce_regularizacoes")),
        sa.UniqueConstraint("tenant_id", "chave", name="uq_nfce_regularizacoes_tenant_chave"),
        sa.UniqueConstraint(
            "tenant_id",
            "fiscal_document_id",
            name="uq_nfce_regularizacoes_tenant_documento",
        ),
    )
    op.create_index(
        "ix_nfce_regularizacoes_tenant_id", "nfce_regularizacoes", ["tenant_id"], unique=False
    )
    op.create_index(
        "ix_nfce_regularizacoes_tenant_status",
        "nfce_regularizacoes",
        ["tenant_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_nfce_regularizacoes_fila",
        "nfce_regularizacoes",
        ["status", "ultima_tentativa_em"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_nfce_regularizacoes_fila", table_name="nfce_regularizacoes")
    op.drop_index("ix_nfce_regularizacoes_tenant_status", table_name="nfce_regularizacoes")
    op.drop_index("ix_nfce_regularizacoes_tenant_id", table_name="nfce_regularizacoes")
    op.drop_table("nfce_regularizacoes")
