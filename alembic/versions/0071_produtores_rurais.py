"""emitente pessoa física (produtor rural) por série no tenant

Revision ID: 0071
Revises: 0064
Create Date: 2026-12-15

Cria `produtores_rurais`: CPF, UF e IE do emitente pessoa física, uma linha por série 920-969 do tenant (NT 2018.001
v1.10, 3.2: uma série por estabelecimento rural; numeração sequencial por CPF). Ver `app/db/models/produtor_rural.py`.

O downgrade **recusa** quando há cadastro: descer apagaria o vínculo série → CPF, e o contador da série ficaria sem
dono (a próxima nota poderia sair por outro CPF na mesma sequência). Vazia, desfaz tudo.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0071"
down_revision: str | None = "0064"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELA = "produtores_rurais"


def upgrade() -> None:
    op.create_table(
        TABELA,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("serie", sa.Integer(), nullable=False),
        sa.Column("cpf", sa.String(length=11), nullable=False),
        sa.Column("uf", sa.String(length=2), nullable=False),
        sa.Column("ie", sa.String(length=14), nullable=False),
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
        sa.CheckConstraint(
            "serie >= 920 AND serie <= 969", name=op.f("ck_produtores_rurais_serie")
        ),
        sa.CheckConstraint("cpf ~ '^[0-9]{11}$'", name=op.f("ck_produtores_rurais_cpf")),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_produtores_rurais_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_produtores_rurais")),
        sa.UniqueConstraint("tenant_id", "serie", name="uq_produtores_rurais_tenant_serie"),
    )


def downgrade() -> None:
    cadastrados = op.get_bind().execute(sa.text(f"select count(*) from {TABELA}")).scalar_one()
    if cadastrados:
        raise RuntimeError(
            f"downgrade da 0071 recusado: {cadastrados} emitente(s) pessoa física cadastrado(s); descer apagaria o "
            "vínculo da série com o CPF e deixaria o contador sem dono"
        )
    op.drop_table(TABELA)
