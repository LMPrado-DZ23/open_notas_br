"""intenção local de cancelamento NFC-e sem transmissão

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-05

The table stores a tenant-scoped local intent. It is not an authorized event.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "nfce_cancelamentos",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("fiscal_document_id", sa.Uuid(), nullable=False),
        sa.Column("chave", sa.String(length=44), nullable=False),
        sa.Column("justificativa", sa.String(length=255), nullable=False),
        sa.Column(
            "ambiente",
            sa.Enum(
                "homologacao",
                "producao",
                name="ambiente_nfce_cancelamento",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "simulated_accepted",
                "simulated_rejected",
                name="status_nfce_cancelamento",
                native_enum=False,
                length=32,
            ),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("ultimo_cstat", sa.String(length=4), nullable=True),
        sa.Column("ultimo_motivo", sa.String(length=500), nullable=True),
        sa.Column("ultima_simulacao_em", sa.DateTime(timezone=True), nullable=True),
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
            name=op.f("fk_nfce_cancelamentos_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "fiscal_document_id"],
            ["fiscal_documents.tenant_id", "fiscal_documents.id"],
            name="fk_nfce_cancelamentos_tenant_documento_fiscal",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_nfce_cancelamentos")),
        sa.UniqueConstraint("tenant_id", "chave", name="uq_nfce_cancelamentos_tenant_chave"),
        sa.UniqueConstraint(
            "tenant_id", "fiscal_document_id", name="uq_nfce_cancelamentos_tenant_documento"
        ),
    )
    op.create_index(
        "ix_nfce_cancelamentos_tenant_id", "nfce_cancelamentos", ["tenant_id"], unique=False
    )
    op.create_index(
        "ix_nfce_cancelamentos_tenant_status",
        "nfce_cancelamentos",
        ["tenant_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_nfce_cancelamentos_tenant_status", table_name="nfce_cancelamentos")
    op.drop_index("ix_nfce_cancelamentos_tenant_id", table_name="nfce_cancelamentos")
    op.drop_table("nfce_cancelamentos")
