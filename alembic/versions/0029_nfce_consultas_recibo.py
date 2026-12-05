"""persiste recibo assíncrono e estado local de consulta NFC-e

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-05

The table and receipt column are local state only; no protocol or transmission.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("fiscal_documents", sa.Column("recibo", sa.String(length=15), nullable=True))
    op.create_table(
        "nfce_consultas_recibo",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("fiscal_document_id", sa.Uuid(), nullable=False),
        sa.Column("chave", sa.String(length=44), nullable=False),
        sa.Column("recibo", sa.String(length=15), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "simulated_processing",
                "simulated_processed",
                "simulated_authorized",
                "simulated_rejected",
                "simulated_not_found",
                name="status_nfce_consulta_recibo",
                native_enum=False,
                length=32,
            ),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("ultimo_cstat", sa.String(length=4), nullable=True),
        sa.Column("ultimo_motivo", sa.String(length=500), nullable=True),
        sa.Column("ultima_simulacao_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tentativas", sa.Integer(), server_default="0", nullable=False),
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
            name=op.f("fk_nfce_consultas_recibo_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "fiscal_document_id"],
            ["fiscal_documents.tenant_id", "fiscal_documents.id"],
            name="fk_nfce_consultas_recibo_tenant_documento_fiscal",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_nfce_consultas_recibo")),
        sa.UniqueConstraint("tenant_id", "chave", name="uq_nfce_consultas_recibo_tenant_chave"),
        sa.UniqueConstraint(
            "tenant_id", "fiscal_document_id", name="uq_nfce_consultas_recibo_tenant_documento"
        ),
    )
    op.create_index(
        "ix_nfce_consultas_recibo_tenant_id", "nfce_consultas_recibo", ["tenant_id"], unique=False
    )
    op.create_index(
        "ix_nfce_consultas_recibo_tenant_status",
        "nfce_consultas_recibo",
        ["tenant_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_nfce_consultas_recibo_tenant_status", table_name="nfce_consultas_recibo")
    op.drop_index("ix_nfce_consultas_recibo_tenant_id", table_name="nfce_consultas_recibo")
    op.drop_table("nfce_consultas_recibo")
    op.drop_column("fiscal_documents", "recibo")
