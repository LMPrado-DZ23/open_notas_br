"""persiste o retorno local do EPEC na fila de regularizacao NFC-e

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-05

All columns are nullable so this is an expand-only migration. EPEC evidence
does not authorize a fiscal document and is never copied to fiscal_documents.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("nfce_regularizacoes", sa.Column("epec_tp_evento", sa.String(length=6)))
    op.add_column("nfce_regularizacoes", sa.Column("epec_cstat_lote", sa.String(length=4)))
    op.add_column("nfce_regularizacoes", sa.Column("epec_motivo_lote", sa.String(length=500)))
    op.add_column("nfce_regularizacoes", sa.Column("epec_cstat_evento", sa.String(length=4)))
    op.add_column("nfce_regularizacoes", sa.Column("epec_motivo_evento", sa.String(length=500)))
    op.add_column("nfce_regularizacoes", sa.Column("epec_protocolo", sa.String(length=20)))
    op.add_column("nfce_regularizacoes", sa.Column("epec_aceito", sa.Boolean()))
    op.add_column(
        "nfce_regularizacoes",
        sa.Column("epec_atualizado_em", sa.DateTime(timezone=True)),
    )


def downgrade() -> None:
    op.drop_column("nfce_regularizacoes", "epec_atualizado_em")
    op.drop_column("nfce_regularizacoes", "epec_aceito")
    op.drop_column("nfce_regularizacoes", "epec_protocolo")
    op.drop_column("nfce_regularizacoes", "epec_motivo_evento")
    op.drop_column("nfce_regularizacoes", "epec_cstat_evento")
    op.drop_column("nfce_regularizacoes", "epec_motivo_lote")
    op.drop_column("nfce_regularizacoes", "epec_cstat_lote")
    op.drop_column("nfce_regularizacoes", "epec_tp_evento")
