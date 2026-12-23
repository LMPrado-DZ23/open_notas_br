"""Contagem das consultas por NSU ou chave na distribuição DF-e (ONB-221).

`dfe_distribuicao_controle.consultas_pontuais`: instantes da última hora, por interessado e ambiente (NT NF-e
2014.002 v1.40 §3.11.4.2, 20 por hora). Coluna com padrão vazio: linha gravada antes continua válida.

Revision ID: 0083
Revises: 0068
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0083"
down_revision: str | None = "0068"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "dfe_distribuicao_controle",
        sa.Column(
            "consultas_pontuais",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("dfe_distribuicao_controle", "consultas_pontuais")
