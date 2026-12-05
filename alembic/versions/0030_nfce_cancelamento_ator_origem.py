"""Atribui proveniência à intenção local de cancelamento NFC-e.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-05

The values identify the authenticated credential without storing a token or PII.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "nfce_cancelamentos",
        sa.Column("solicitado_por", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "nfce_cancelamentos",
        sa.Column("origem", sa.String(length=16), nullable=True),
    )
    # Intenções criadas antes de D5 não têm como recuperar a credencial original.
    # Mantê-las explicitamente como legado preserva a trilha sem inventar um ator.
    op.execute(
        sa.text(
            "UPDATE nfce_cancelamentos "
            "SET solicitado_por = 'legado', origem = 'legado' "
            "WHERE solicitado_por IS NULL OR origem IS NULL"
        )
    )
    op.alter_column("nfce_cancelamentos", "solicitado_por", nullable=False)
    op.alter_column("nfce_cancelamentos", "origem", nullable=False)
    op.create_check_constraint(
        "ck_nfce_cancelamentos_solicitado_por_valido",
        "nfce_cancelamentos",
        "length(btrim(solicitado_por)) > 0",
    )
    op.create_check_constraint(
        "ck_nfce_cancelamentos_origem",
        "nfce_cancelamentos",
        "origem IN ('api_key', 'usuario', 'interno', 'legado')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_nfce_cancelamentos_origem", "nfce_cancelamentos", type_="check")
    op.drop_constraint(
        "ck_nfce_cancelamentos_solicitado_por_valido",
        "nfce_cancelamentos",
        type_="check",
    )
    op.drop_column("nfce_cancelamentos", "origem")
    op.drop_column("nfce_cancelamentos", "solicitado_por")
