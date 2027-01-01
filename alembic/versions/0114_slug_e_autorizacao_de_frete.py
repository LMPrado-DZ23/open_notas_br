"""slug da empresa único por consumidor e pedido de autorização do frete de uso único

Revision ID: 0114
Revises: 0106
Create Date: 2026-12-31

`tenants.slug` passa a ser único dentro de cada consumidor. O que já existe continua válido.

`frete_autorizacoes` guarda o pedido de autorização em aberto de cada empresa. O que foi pedido antes da migration não tem
linha: o lojista refaz a autorização.

O downgrade recusa quando dois consumidores têm empresa com o mesmo slug: a restrição antiga não os aceita, e renomear
empresa é decisão do dono. Os pedidos de autorização em aberto se perdem.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0114"
down_revision: str | None = "0106"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GLOBAL = "uq_tenants_slug"
POR_CONSUMIDOR = "uq_tenants_consumidor_slug"


def upgrade() -> None:
    op.create_unique_constraint(POR_CONSUMIDOR, "tenants", ["consumidor_id", "slug"])
    op.drop_constraint(GLOBAL, "tenants", type_="unique")
    op.create_table(
        "frete_autorizacoes",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("estado_hash", sa.String(64), nullable=False),
        sa.Column("chave_hash", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", name=op.f("pk_frete_autorizacoes")),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_frete_autorizacoes_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
    )


def downgrade() -> None:
    op.execute("LOCK TABLE tenants IN SHARE ROW EXCLUSIVE MODE")
    repetidos = op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM (SELECT 1 FROM tenants GROUP BY slug HAVING count(*) > 1) AS iguais"
        )
    )
    if repetidos:
        raise RuntimeError(
            f"downgrade recusado: {repetidos} slug(s) em mais de um consumidor, e a versão anterior só aceita um; "
            "troque o slug de uma das empresas antes"
        )
    op.drop_table("frete_autorizacoes")
    op.create_unique_constraint(GLOBAL, "tenants", ["slug"])
    op.drop_constraint(POR_CONSUMIDOR, "tenants", type_="unique")
