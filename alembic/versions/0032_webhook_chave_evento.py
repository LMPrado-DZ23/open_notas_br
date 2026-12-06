"""webhook: chave canônica do evento para deduplicar entrega

Revision ID: 0032
Revises: 0030
Create Date: 2026-12-05

Decisão do dono (D16): a entrega é identificada por `<familia>:<chave>:<tipo_evento>:<desfecho>`.
O `UNIQUE (tenant_id, chave_evento)` deixa o banco recusar a segunda entrega do mesmo fato; NULL
(entrega sem identidade fiscal, como as de lote) fica fora da regra porque Postgres não compara NULL.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "webhook_deliveries", sa.Column("chave_evento", sa.String(length=160), nullable=True)
    )
    op.create_unique_constraint(
        "uq_webhook_deliveries_tenant_chave_evento",
        "webhook_deliveries",
        ["tenant_id", "chave_evento"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_webhook_deliveries_tenant_chave_evento", "webhook_deliveries", type_="unique"
    )
    op.drop_column("webhook_deliveries", "chave_evento")
