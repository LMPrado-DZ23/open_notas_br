"""Inutilizações de numeração persistidas.

Revision ID: 0019
Revises: 0018

Motivo (F2): inutilização aprovada sem registro é pior que não inutilizar. O número deixa de ser pendente na
SEFAZ e a empresa não tem como provar **quando** nem **sob qual protocolo** pediu — e é justamente esse
protocolo que a fiscalização pede.

Duas garantias ficam no banco, não na disciplina do código:

- `UNIQUE (tenant, cnpj, modelo, serie, ano, numero_inicial, numero_final)`: pedir duas vezes a mesma faixa é
  rejeição na SEFAZ (256) e, pior, duas linhas contando a mesma história;
- o `proc_inutilizacao` guarda o retorno oficial com o protocolo, e o `xml_pedido` o que assinamos.

Sem `updated_at`: assim como o evento, é registro histórico — corrigir é pedir outra faixa, não editar a linha.
`downgrade()` remove a tabela; a migration é testada com `upgrade → downgrade → upgrade`.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "nfe_inutilizacoes",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("cuf", sa.String(length=2), nullable=False),
        sa.Column("ano", sa.String(length=2), nullable=False),
        sa.Column("cnpj", sa.String(length=14), nullable=False),
        sa.Column("modelo", sa.String(length=2), nullable=False),
        sa.Column("serie", sa.String(length=3), nullable=False),
        sa.Column("numero_inicial", sa.String(length=9), nullable=False),
        sa.Column("numero_final", sa.String(length=9), nullable=False),
        sa.Column("justificativa", sa.String(length=255), nullable=False),
        sa.Column("cstat", sa.String(length=4)),
        sa.Column("motivo", sa.Text()),
        sa.Column("protocolo", sa.String(length=15)),
        sa.Column("xml_pedido", sa.Text()),
        sa.Column("proc_inutilizacao", sa.Text()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "cnpj",
            "modelo",
            "serie",
            "ano",
            "numero_inicial",
            "numero_final",
            name="uq_nfe_inutilizacoes_faixa",
        ),
    )
    op.create_index("ix_nfe_inutilizacoes_tenant", "nfe_inutilizacoes", ["tenant_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_nfe_inutilizacoes_tenant", table_name="nfe_inutilizacoes")
    op.drop_table("nfe_inutilizacoes")
