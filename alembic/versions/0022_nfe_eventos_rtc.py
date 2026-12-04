"""Migration 0022: eventos RTC da reforma (`nfe_eventos_rtc`).

Revisão reservada em `docs/MIGRATIONS-RESERVA.md` antes de começar (regra E4).

Tabela própria, e não `nfe_eventos`: o evento RTC carrega dados por item (quantidade, valores de IBS/CBS) que
`nfe_eventos` não modela. Guardar o XML assinado é a evidência do que foi enviado ao autorizador.

Reversível: o `downgrade` remove índice e tabela.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "nfe_eventos_rtc",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("chave", sa.String(length=44), nullable=False),
        sa.Column("tipo_evento", sa.String(length=6), nullable=False),
        sa.Column("sequencia", sa.Integer(), nullable=False),
        sa.Column("ambiente", sa.String(length=1), nullable=False),
        sa.Column("cstat", sa.String(length=4), nullable=False),
        sa.Column("motivo", sa.Text(), nullable=True),
        sa.Column("protocolo", sa.String(length=20), nullable=True),
        sa.Column("xml_evento", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_nfe_eventos_rtc_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_nfe_eventos_rtc")),
        sa.UniqueConstraint(
            "tenant_id", "chave", "tipo_evento", "sequencia", name="uq_nfe_eventos_rtc_evento"
        ),
    )
    op.create_index(
        "ix_nfe_eventos_rtc_tenant_chave",
        "nfe_eventos_rtc",
        ["tenant_id", "chave"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_nfe_eventos_rtc_tenant_chave", table_name="nfe_eventos_rtc")
    op.drop_table("nfe_eventos_rtc")
