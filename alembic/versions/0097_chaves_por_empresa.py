"""várias chaves por empresa, criação idempotente e autorização sem revelar o consumidor

Revision ID: 0097
Revises: 0091
Create Date: 2026-12-28

Duas tabelas novas e vazias, e em `vinculos_consumidor` uma coluna anulável no lugar da obrigatoriedade de
`consumidor_id`. Nenhuma linha existente muda: toda chave que já valia continua valendo, com os mesmos escopos e prazo, e
o código anterior continua válido durante o deploy.

O downgrade **recusa** enquanto houver chave por empresa ou autorização sem consumidor: desfazer apagaria credencial em
uso e o registro do que a empresa autorizou. O registro de criação idempotente sai junto: sem ele, a repetição volta a
responder que o identificador já existe, e nada se duplica.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0097"
down_revision: str | None = "0091"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHAVES = "chaves_tenant"
CRIACOES = "criacoes_idempotentes"
VINCULOS = "vinculos_consumidor"


def _datas() -> list[sa.Column]:
    return [
        sa.Column(nome, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)
        for nome in ("created_at", "updated_at")
    ]


def _fk(tabela: str, coluna: str, alvo: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [coluna], [f"{alvo}.id"], name=op.f(f"fk_{tabela}_{coluna}_{alvo}"), ondelete="CASCADE"
    )


def upgrade() -> None:
    op.create_table(
        CHAVES,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("nome", sa.String(120), nullable=False),
        sa.Column("prefixo", sa.String(16), nullable=False),
        sa.Column("chave_hash", sa.String(64), nullable=False),
        sa.Column("escopos", postgresql.JSONB(astext_type=sa.Text())),
        sa.Column("expira_em", sa.DateTime(timezone=True)),
        sa.Column("revogada_em", sa.DateTime(timezone=True)),
        sa.Column(
            "principal_anterior", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        *_datas(),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{CHAVES}")),
        sa.UniqueConstraint("chave_hash", name=op.f(f"uq_{CHAVES}_chave_hash")),
        _fk(CHAVES, "tenant_id", "tenants"),
        sa.CheckConstraint(
            "principal_anterior OR escopos IS NOT NULL",
            name=op.f(f"ck_{CHAVES}_escopos_declarados"),
        ),
        sa.CheckConstraint(
            "NOT principal_anterior OR expira_em IS NOT NULL",
            name=op.f(f"ck_{CHAVES}_anterior_com_prazo"),
        ),
    )
    op.create_index(op.f(f"ix_{CHAVES}_tenant_id"), CHAVES, ["tenant_id"])

    op.create_table(
        CRIACOES,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("consumidor_id", sa.Uuid()),
        sa.Column("chave_hash", sa.String(64), nullable=False),
        sa.Column("impressao", sa.String(64), nullable=False),
        sa.Column("prefixo", sa.String(16), nullable=False),
        sa.Column("pedida_por", sa.String(80), nullable=False),
        sa.Column("em_uso_desde", sa.DateTime(timezone=True)),
        sa.Column("tenant_id", sa.Uuid()),
        sa.Column("consumidor_criado_id", sa.Uuid()),
        *_datas(),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{CRIACOES}")),
        sa.UniqueConstraint(
            "consumidor_id",
            "chave_hash",
            name="uq_criacoes_idempotentes_chave",
            postgresql_nulls_not_distinct=True,
        ),
        _fk(CRIACOES, "consumidor_id", "consumidores"),
        _fk(CRIACOES, "tenant_id", "tenants"),
        _fk(CRIACOES, "consumidor_criado_id", "consumidores"),
        sa.CheckConstraint(
            "(tenant_id IS NULL) <> (consumidor_criado_id IS NULL)",
            name=op.f(f"ck_{CRIACOES}_um_recurso"),
        ),
    )
    op.create_index(op.f(f"ix_{CRIACOES}_tenant_id"), CRIACOES, ["tenant_id"])

    op.add_column(VINCULOS, sa.Column("consumidor_slug", sa.String(64)))
    op.alter_column(VINCULOS, "consumidor_id", existing_type=sa.Uuid(), nullable=True)
    op.create_check_constraint(
        op.f(f"ck_{VINCULOS}_consumidor_ou_slug"),
        VINCULOS,
        "(consumidor_id IS NULL) <> (consumidor_slug IS NULL)",
    )
    op.create_index(
        "uq_vinculos_consumidor_sem_consumidor",
        VINCULOS,
        ["tenant_id", "consumidor_slug"],
        unique=True,
        postgresql_where=sa.text("revogado_em IS NULL AND consumidor_id IS NULL"),
    )


def downgrade() -> None:
    conexao = op.get_bind()
    chaves = conexao.execute(sa.text(f"select count(*) from {CHAVES}")).scalar_one()
    pendentes = conexao.execute(
        sa.text(f"select count(*) from {VINCULOS} where consumidor_id is null")
    ).scalar_one()
    if chaves or pendentes:
        raise RuntimeError(
            f"downgrade recusado: {CHAVES} tem {chaves} linha(s) e {VINCULOS} tem {pendentes} autorização(ões) sem "
            "consumidor; desfazer apagaria credencial em uso e o registro do que a empresa autorizou"
        )
    op.drop_index("uq_vinculos_consumidor_sem_consumidor", table_name=VINCULOS)
    op.drop_constraint(op.f(f"ck_{VINCULOS}_consumidor_ou_slug"), VINCULOS, type_="check")
    op.alter_column(VINCULOS, "consumidor_id", existing_type=sa.Uuid(), nullable=False)
    op.drop_column(VINCULOS, "consumidor_slug")
    op.drop_table(CRIACOES)
    op.drop_table(CHAVES)
