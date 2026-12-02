"""Auditoria append-only: registro imutável de ações de emissão e administrativas.

Revision ID: 0017
Revises: 0016

Motivo (C1, exigida desde a F0 e agora usada pela emissão de NF-e): a trilha de auditoria precisa ser
**imutável**. Guardar em tabela comum e prometer "não atualizamos" é promessa, não garantia: um bug, um
`UPDATE` manual ou um ORM mal usado reescrevem a história.

Aqui a imutabilidade é do banco: um trigger recusa `UPDATE` e `DELETE` em `auditoria_eventos`. Nem a
aplicação nem o operador com SQL direto conseguem alterar o passado. `downgrade()` remove o trigger e a
tabela, e a migration é testada com `upgrade → downgrade → upgrade`.

Sem `updated_at` de propósito: linha que não pode ser atualizada não tem "última alteração".
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

TABELA = "auditoria_eventos"

#: Recusa `UPDATE`/`DELETE`. `RAISE EXCEPTION` aborta a transação inteira: não existe "quase auditoria".
_FUNCAO_APPEND_ONLY = f"""
CREATE FUNCTION {TABELA}_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'auditoria_eventos é append-only: % não é permitido', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;
"""

_TRIGGER = f"""
CREATE TRIGGER trg_{TABELA}_append_only
    BEFORE UPDATE OR DELETE ON {TABELA}
    FOR EACH ROW EXECUTE FUNCTION {TABELA}_append_only();
"""


def upgrade() -> None:
    op.create_table(
        TABELA,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("acao", sa.String(length=60), nullable=False),
        sa.Column("recurso_tipo", sa.String(length=40), nullable=False),
        sa.Column("recurso_id", sa.String(length=80), nullable=True),
        sa.Column("ator", sa.String(length=120), nullable=False),
        sa.Column("resultado", sa.String(length=40), nullable=True),
        sa.Column("detalhe", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "criado_em", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{TABELA}"),
    )
    op.create_index(f"ix_{TABELA}_tenant_id", TABELA, ["tenant_id"])
    op.create_index(f"ix_{TABELA}_criado_em", TABELA, ["criado_em"])
    op.execute(_FUNCAO_APPEND_ONLY)
    op.execute(_TRIGGER)


def downgrade() -> None:
    op.execute(f"DROP TRIGGER IF EXISTS trg_{TABELA}_append_only ON {TABELA}")
    op.execute(f"DROP FUNCTION IF EXISTS {TABELA}_append_only()")
    op.drop_index(f"ix_{TABELA}_criado_em", table_name=TABELA)
    op.drop_index(f"ix_{TABELA}_tenant_id", table_name=TABELA)
    op.drop_table(TABELA)
