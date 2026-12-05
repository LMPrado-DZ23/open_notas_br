"""impede vínculo cruzado entre tenant e documento da regularização NFC-e

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-05

The queue row must reference a fiscal document owned by the same tenant. The
application query already enforces this; the composite FK makes it a database
invariant as well.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_fiscal_documents_tenant_id",
        "fiscal_documents",
        ["tenant_id", "id"],
    )
    op.drop_constraint(
        "fk_nfce_regularizacoes_fiscal_document_id_fiscal_documents",
        "nfce_regularizacoes",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_nfce_regularizacoes_tenant_documento_fiscal",
        "nfce_regularizacoes",
        "fiscal_documents",
        ["tenant_id", "fiscal_document_id"],
        ["tenant_id", "id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_nfce_regularizacoes_tenant_documento_fiscal",
        "nfce_regularizacoes",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_nfce_regularizacoes_fiscal_document_id_fiscal_documents",
        "nfce_regularizacoes",
        "fiscal_documents",
        ["fiscal_document_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.drop_constraint("uq_fiscal_documents_tenant_id", "fiscal_documents", type_="unique")
