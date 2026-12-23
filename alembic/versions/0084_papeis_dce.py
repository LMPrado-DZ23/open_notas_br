"""papéis do tenant na DC-e (ONB-181)

Revision ID: 0084
Revises: 0068
Create Date: 2026-12-23

`tenants.papeis_dce`, anulável: tenant que já existe fica sem declaração e emite como antes. O `down_revision` é a cabeça
da base deste lote; o integrador religa a cadeia na mescla.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0084"
down_revision: str | None = "0068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("papeis_dce", postgresql.JSONB(astext_type=sa.Text())))


def downgrade() -> None:
    op.drop_column("tenants", "papeis_dce")
