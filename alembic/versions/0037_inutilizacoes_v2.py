"""contrato v2: inutilização idempotente por referência

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-10

Tabela nova `inutilizacoes_v2` (ONB-042): a referência do cliente, o hash do pedido e a ligação com a linha de
`nfe_inutilizacoes` que guarda o protocolo. Nenhuma tabela existente muda.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "inutilizacoes_v2",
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
        sa.Column("ambiente", sa.String(length=12), nullable=False),
        sa.Column("estado", sa.String(length=30), nullable=False),
        sa.Column(
            "nfe_inutilizacao_id",
            sa.Uuid(),
            sa.ForeignKey("nfe_inutilizacoes.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("rejeicao", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "modelo",
            "referencia",
            name="uq_inutilizacoes_v2_tenant_modelo_referencia",
        ),
    )


def downgrade() -> None:
    op.drop_table("inutilizacoes_v2")
