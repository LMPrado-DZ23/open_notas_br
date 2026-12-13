"""venda → documento (regras e vendas) e responsável técnico com CSRT por UF

Revision ID: 0046
Revises: 0043
Create Date: 2026-12-13

Só tabelas novas e vazias (V7 §10.2 e §10.10, ADR 0016): nenhuma tabela existente muda, então o upgrade é seguro
com qualquer volume de dados e o código anterior continua válido durante o deploy.

1. `regras_documento`: a lista ordenada de regras gatilho → condição → ação de cada tenant;
2. `vendas`: a venda recebida, única por `(tenant, referencia)`, com o hash canônico do corpo;
3. `responsaveis_tecnicos`: o grupo `infRespTec` do tenant;
4. `csrt_tenant`: o CSRT selado por `(tenant, uf, idCSRT)`.

O downgrade **recusa** quando há dado em qualquer uma delas, como a 0041 e a 0043: desfazer apagaria vendas que
ainda esperam o pagamento e o CSRT que a SEFAZ entregou, sem rastro. Vazias, desfaz tudo.

`down_revision` aponta para a 0043 nesta branch; a integração reencadeia depois da 0044 e da 0045.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0046"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELAS = ("csrt_tenant", "responsaveis_tecnicos", "vendas", "regras_documento")


def _comuns(tabela: str) -> list[sa.SchemaItem]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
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
            name=op.f(f"fk_{tabela}_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{tabela}")),
    ]


def upgrade() -> None:
    op.create_table(
        "regras_documento",
        *_comuns("regras_documento"),
        sa.Column("versao", sa.Integer(), nullable=False),
        sa.Column("regras", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.UniqueConstraint("tenant_id", name="uq_regras_documento_tenant"),
    )
    op.create_table(
        "vendas",
        *_comuns("vendas"),
        sa.Column("referencia", sa.String(length=32), nullable=False),
        sa.Column("hash_pedido", sa.String(length=64), nullable=False),
        sa.Column("estado", sa.String(length=30), nullable=False),
        sa.Column("corpo", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("modelo", sa.String(length=10), nullable=True),
        sa.Column("gatilho", sa.String(length=30), nullable=True),
        sa.Column("regra", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("regras_versao", sa.Integer(), nullable=True),
        sa.Column("pagamento_confirmado_em", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "referencia", name="uq_vendas_tenant_referencia"),
    )
    op.create_table(
        "responsaveis_tecnicos",
        *_comuns("responsaveis_tecnicos"),
        sa.Column("cnpj", sa.String(length=14), nullable=False),
        sa.Column("contato", sa.String(length=60), nullable=False),
        sa.Column("email", sa.String(length=60), nullable=False),
        sa.Column("fone", sa.String(length=14), nullable=False),
        sa.UniqueConstraint("tenant_id", name="uq_responsaveis_tecnicos_tenant"),
    )
    op.create_table(
        "csrt_tenant",
        *_comuns("csrt_tenant"),
        sa.Column("uf", sa.String(length=2), nullable=False),
        sa.Column("id_csrt", sa.String(length=2), nullable=False),
        sa.Column("csrt_selado", sa.LargeBinary(), nullable=False),
        sa.UniqueConstraint("tenant_id", "uf", "id_csrt", name="uq_csrt_tenant_uf_id"),
    )


def downgrade() -> None:
    conexao = op.get_bind()
    com_dado = [
        tabela
        for tabela in TABELAS
        if conexao.execute(sa.text(f"select count(*) from {tabela}")).scalar_one()
    ]
    if com_dado:
        raise RuntimeError(
            "downgrade da 0046 recusado: há dado em "
            + ", ".join(com_dado)
            + "; desfazer apagaria vendas pendentes, regras e o CSRT sem rastro"
        )
    for tabela in TABELAS:
        op.drop_table(tabela)
