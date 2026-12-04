"""Migration 0023: identidade e RBAC (`usuarios`, `papeis`, `papel_permissoes`, `usuario_papeis`, `credenciais_servico`).

Revisão reservada em `docs/MIGRATIONS-RESERVA.md` antes de começar (E4).

Escopo (ADR-015): o motor não guarda senha nem fator MFA — guarda a identidade provada pelo provedor, o vínculo de
papéis **com escopo** (tenant/empresa/estabelecimento) e credencial de serviço com hash.

Reversível: o `downgrade` remove índices e tabelas na ordem inversa das dependências.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "usuarios",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("provedor", sa.String(length=64), nullable=False),
        sa.Column("sujeito", sa.String(length=255), nullable=False),
        sa.Column("nome", sa.String(length=255), nullable=True),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("ativo", sa.Boolean(), nullable=False),
        sa.Column("mfa_verificado_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("mfa_contexto", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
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
            name=op.f("fk_usuarios_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_usuarios")),
        sa.UniqueConstraint("tenant_id", "provedor", "sujeito", name="uq_usuarios_identidade"),
    )
    op.create_index("ix_usuarios_tenant_email", "usuarios", ["tenant_id", "email"], unique=False)

    op.create_table(
        "papeis",
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("nome", sa.String(length=64), nullable=False),
        sa.Column("descricao", sa.Text(), nullable=True),
        sa.Column("sistema", sa.Boolean(), nullable=False),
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
            name=op.f("fk_papeis_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_papeis")),
        sa.UniqueConstraint("tenant_id", "nome", name="uq_papeis_tenant_nome"),
    )
    op.create_index("ix_papeis_tenant", "papeis", ["tenant_id"], unique=False)

    op.create_table(
        "papel_permissoes",
        sa.Column("papel_id", sa.Uuid(), nullable=False),
        sa.Column("permissao", sa.String(length=96), nullable=False),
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
            ["papel_id"],
            ["papeis.id"],
            name=op.f("fk_papel_permissoes_papel_id_papeis"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_papel_permissoes")),
        sa.UniqueConstraint("papel_id", "permissao", name="uq_papel_permissoes_par"),
    )

    op.create_table(
        "usuario_papeis",
        sa.Column("usuario_id", sa.Uuid(), nullable=False),
        sa.Column("papel_id", sa.Uuid(), nullable=False),
        sa.Column("empresa_id", sa.Uuid(), nullable=True),
        sa.Column("estabelecimento_id", sa.Uuid(), nullable=True),
        sa.Column("valido_ate", sa.DateTime(timezone=True), nullable=True),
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
            ["usuario_id"],
            ["usuarios.id"],
            name=op.f("fk_usuario_papeis_usuario_id_usuarios"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["papel_id"],
            ["papeis.id"],
            name=op.f("fk_usuario_papeis_papel_id_papeis"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_usuario_papeis")),
        sa.UniqueConstraint(
            "usuario_id",
            "papel_id",
            "empresa_id",
            "estabelecimento_id",
            name="uq_usuario_papeis_vinculo",
        ),
    )
    op.create_index("ix_usuario_papeis_usuario", "usuario_papeis", ["usuario_id"], unique=False)

    op.create_table(
        "credenciais_servico",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("nome", sa.String(length=120), nullable=False),
        sa.Column("chave_hash", sa.String(length=128), nullable=False),
        sa.Column("prefixo", sa.String(length=12), nullable=False),
        sa.Column("escopos", postgresql.ARRAY(sa.String(length=64)), nullable=False),
        sa.Column("expira_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revogada_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rotacoes", sa.Integer(), nullable=False),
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
            name=op.f("fk_credenciais_servico_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_credenciais_servico")),
        sa.UniqueConstraint("chave_hash", name="uq_credenciais_servico_hash"),
    )
    op.create_index(
        "ix_credenciais_servico_tenant", "credenciais_servico", ["tenant_id", "nome"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_credenciais_servico_tenant", table_name="credenciais_servico")
    op.drop_table("credenciais_servico")
    op.drop_index("ix_usuario_papeis_usuario", table_name="usuario_papeis")
    op.drop_table("usuario_papeis")
    op.drop_table("papel_permissoes")
    op.drop_index("ix_papeis_tenant", table_name="papeis")
    op.drop_table("papeis")
    op.drop_index("ix_usuarios_tenant_email", table_name="usuarios")
    op.drop_table("usuarios")
