"""contrato v2: documentos e eventos idempotentes por referência

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-10

Duas tabelas novas e nenhuma alteração nas existentes: o contrato v1 continua intacto.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "documentos_v2",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("modelo", sa.String(length=20), nullable=False),
        sa.Column("referencia", sa.String(length=32), nullable=False),
        sa.Column("hash_pedido", sa.String(length=64), nullable=False),
        sa.Column("substitui_referencia", sa.String(length=32), nullable=True),
        sa.Column("ambiente", sa.String(length=12), nullable=False),
        sa.Column("estado", sa.String(length=30), nullable=False),
        sa.Column(
            "fiscal_document_id",
            sa.Uuid(),
            sa.ForeignKey("fiscal_documents.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("calculo", postgresql.JSONB(), nullable=False),
        sa.Column("rejeicao", postgresql.JSONB(), nullable=True),
        sa.Column("sequencia_aviso", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "tenant_id", "modelo", "referencia", name="uq_documentos_v2_tenant_modelo_referencia"
        ),
    )
    op.create_index("ix_documentos_v2_fiscal_document", "documentos_v2", ["fiscal_document_id"])
    op.create_table(
        "eventos_v2",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "documento_id",
            sa.Uuid(),
            sa.ForeignKey("documentos_v2.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("tipo", sa.String(length=30), nullable=False),
        sa.Column("idempotencia", sa.String(length=64), nullable=False),
        sa.Column("hash_pedido", sa.String(length=64), nullable=False),
        sa.Column("estado", sa.String(length=30), nullable=False),
        sa.Column(
            "nfe_evento_id",
            sa.Uuid(),
            sa.ForeignKey("nfe_eventos.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("rejeicao", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "documento_id", "idempotencia", name="uq_eventos_v2_documento_idempotencia"
        ),
    )


def downgrade() -> None:
    op.drop_table("eventos_v2")
    op.drop_index("ix_documentos_v2_fiscal_document", table_name="documentos_v2")
    op.drop_table("documentos_v2")
