"""Regime do prestador com vigência na configuração fiscal (pendência REGIME-NA-COMPETENCIA)

Revision ID: 0079
Revises: 0068
Create Date: 2026-12-19

Duas colunas anuláveis em `tenant_fiscal_configs`, sem preencher nada: o regime gravado continua sendo o atual, e desde
quando ele vale só o tenant diz. Com `regime_inicio` nulo, ele só é conhecido no mês corrente. O código anterior ignora as
duas colunas.

A descida recusa quando algum tenant já declarou vigência: apagá-la faria a nota retroativa perder o regime informado.

O número 0079 e o `down_revision` 0068 são provisórios: o integrador religa a cadeia na mescla.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0079"
down_revision: str | None = "0068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELA = "tenant_fiscal_configs"


def upgrade() -> None:
    op.add_column(TABELA, sa.Column("regime_inicio", sa.Date(), nullable=True))
    op.add_column(
        TABELA,
        sa.Column("regimes_anteriores", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    declaradas = op.get_bind().execute(
        sa.text(
            f"select count(*) from {TABELA} where regime_inicio is not null or regimes_anteriores is not null"
        )
    )
    if declaradas.scalar_one():
        raise RuntimeError(
            "downgrade da 0079 recusado: há configuração fiscal com a vigência do regime declarada; desfazer a "
            "apagaria e a nota retroativa perderia o regime informado pelo tenant"
        )
    op.drop_column(TABELA, "regimes_anteriores")
    op.drop_column(TABELA, "regime_inicio")
