"""conteúdo que cada pedido de evento do `/v2` mandou

Revision ID: 0100
Revises: 0091
Create Date: 2026-12-28

`eventos_v2.detalhe_sha256` (anulável): SHA-256 do `detEvento` canônico, gravado com a intenção
(`app.core.retorno_de_evento.ligar_pedido`). A linha do evento pode passar a outro conteúdo; com ele, o pedido só fica `registrado`
com prova do seu. O pedido já gravado fica nulo, e vale a ligação dele, como antes.

O downgrade não recusa: a versão anterior não lê a coluna.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0100"
down_revision: str | None = "0091"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("eventos_v2", sa.Column("detalhe_sha256", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("eventos_v2", "detalhe_sha256")
