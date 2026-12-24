"""Cota e bloqueio da distribuição DF-e por interessado no Ambiente Nacional (ONB-221).

`dfe_uso_por_interessado`: por documento, interessado e ambiente, sem tenant (NT NF-e 2014.002 v1.40
§3.11.4.2: o bloqueio é do CNPJ). A espera de consumo indevido ainda em curso nos controles por tenant é copiada.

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
    op.create_table(
        "dfe_uso_por_interessado",
        sa.Column("documento", sa.String(length=8), nullable=False),
        sa.Column("interessado", sa.String(length=14), nullable=False),
        sa.Column("ambiente", sa.String(length=1), nullable=False),
        sa.Column(
            "consultas_pontuais",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("bloqueado_ate", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint(
            "documento", "interessado", "ambiente", name=op.f("pk_dfe_uso_por_interessado")
        ),
    )
    op.execute(
        "INSERT INTO dfe_uso_por_interessado (documento, interessado, ambiente, bloqueado_ate) "
        "SELECT documento, cnpj, ambiente, max(proxima_consulta_em) FROM dfe_distribuicao_controle "
        "WHERE motivo_espera = 'consumo_indevido' AND proxima_consulta_em > now() "
        "GROUP BY documento, cnpj, ambiente"
    )


def downgrade() -> None:
    # A espera de cada tenant continua em `dfe_distribuicao_controle`; só a contagem da última hora se perde.
    op.drop_table("dfe_uso_por_interessado")
