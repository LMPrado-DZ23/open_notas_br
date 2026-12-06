"""guarda artefato assinado local do cancelamento NFC-e

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-06

O artefato permanece local. Esta migration não cria transporte nem representa
registro do evento no autorizador.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "nfce_cancelamentos",
        sa.Column("xml_evento_preparado", sa.Text(), nullable=True),
    )
    op.add_column(
        "nfce_cancelamentos",
        sa.Column("evento_preparado_em", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "nfce_cancelamentos",
        sa.Column("certificado_fingerprint_sha256", sa.String(length=64), nullable=True),
    )
    op.create_check_constraint(
        "ck_nfce_cancelamentos_fingerprint_sha256",
        "nfce_cancelamentos",
        "certificado_fingerprint_sha256 IS NULL OR length(certificado_fingerprint_sha256) = 64",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_nfce_cancelamentos_fingerprint_sha256",
        "nfce_cancelamentos",
        type_="check",
    )
    op.drop_column("nfce_cancelamentos", "certificado_fingerprint_sha256")
    op.drop_column("nfce_cancelamentos", "evento_preparado_em")
    op.drop_column("nfce_cancelamentos", "xml_evento_preparado")
