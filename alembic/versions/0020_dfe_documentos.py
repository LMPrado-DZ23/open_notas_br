"""DF-e recebidos (`dfe_documentos`) e controle de NSU (`dfe_controle`)

Revision ID: 0020
Revises: 0019

`UNIQUE (tenant_id, nsu)` é o que garante "sem duplicata sob reprocessamento": pedir o mesmo intervalo de NSU
duas vezes é comportamento normal, e sem a restrição o banco acumularia a mesma nota. `dfe_controle` guarda o
`ultNSU` devolvido pelo autorizador — a fonte da verdade para não abrir lacuna.

Reversível: o `downgrade` remove as duas tabelas, que são de dado recebido, não de documento emitido.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "dfe_controle",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "ultimo_nsu", sa.String(length=15), server_default="000000000000000", nullable=False
        ),
        sa.Column(
            "max_nsu", sa.String(length=15), server_default="000000000000000", nullable=False
        ),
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
            name=op.f("fk_dfe_controle_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dfe_controle")),
        sa.UniqueConstraint("tenant_id", name="uq_dfe_controle_tenant"),
    )
    op.create_table(
        "dfe_documentos",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("nsu", sa.String(length=15), nullable=False),
        sa.Column("schema", sa.String(length=40), nullable=False),
        sa.Column("chave", sa.String(length=44), nullable=True),
        sa.Column("xml", sa.Text(), nullable=False),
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
            name=op.f("fk_dfe_documentos_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dfe_documentos")),
        sa.UniqueConstraint("tenant_id", "nsu", name="uq_dfe_documentos_tenant_nsu"),
    )
    op.create_index(
        "ix_dfe_documentos_tenant_chave", "dfe_documentos", ["tenant_id", "chave"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_dfe_documentos_tenant_chave", table_name="dfe_documentos")
    op.drop_table("dfe_documentos")
    op.drop_table("dfe_controle")
