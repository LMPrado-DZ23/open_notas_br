"""alíquotas de IBS/CBS informadas pelo contribuinte e ISS indeterminado na apuração pendente

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-12

- `tenant_aliquotas_ibscbs`: alíquotas de CBS e IBS (frações 0..1) que o contribuinte informa para um ano
  sem referência oficial, com o ato que as sustenta (`fonte_ato`, obrigatório e não vazio) e a credencial
  que gravou (`informado_por`). Uma por `(tenant, ano)`. A tabela oficial do ano vence sempre; quem garante
  isso é a aplicação, que recusa gravar para ano com referência.
- `tax_assessments.total_iss` passa a aceitar `NULL` e perde o `server_default` 0: fatura com desconto acima
  do valor do serviço tem base de ISS negativa, e o ISS dela é indeterminado. Somar o negativo reduziria o
  ISS das outras faturas; somar zero seria total incompleto lido como apurado. A apuração já fica pendente
  por essa fatura, então o total de ISS fica nulo como o de tributos.
- CHECK `ck_tax_assessments_total_iss_pendente`: total de ISS nulo só em apuração pendente.

O downgrade **recusa** quando há apuração com ISS nulo (o esquema anterior só a representaria inventando
um zero). As alíquotas informadas saem junto com a tabela: cada apuração que as usou guarda cópia delas no
próprio payload, então nenhum total já consolidado perde a fonte.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELA = "tenant_aliquotas_ibscbs"
CHECK_ISS = "ck_tax_assessments_total_iss_pendente"


def upgrade() -> None:
    op.create_table(
        TABELA,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("ano", sa.Integer(), nullable=False),
        sa.Column("aliquota_cbs", sa.Numeric(precision=7, scale=6), nullable=False),
        sa.Column("aliquota_ibs", sa.Numeric(precision=7, scale=6), nullable=False),
        sa.Column("fonte_ato", sa.Text(), nullable=False),
        sa.Column("informado_por", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("tenant_id", "ano", name="uq_tenant_aliquotas_ibscbs_tenant_ano"),
        sa.CheckConstraint(
            "aliquota_cbs >= 0 AND aliquota_cbs <= 1",
            name=op.f("ck_tenant_aliquotas_ibscbs_aliquota_cbs_faixa"),
        ),
        sa.CheckConstraint(
            "aliquota_ibs >= 0 AND aliquota_ibs <= 1",
            name=op.f("ck_tenant_aliquotas_ibscbs_aliquota_ibs_faixa"),
        ),
        sa.CheckConstraint(
            "length(btrim(fonte_ato)) > 0",
            name=op.f("ck_tenant_aliquotas_ibscbs_fonte_ato_preenchida"),
        ),
    )
    op.alter_column(
        "tax_assessments",
        "total_iss",
        existing_type=sa.Numeric(precision=15, scale=2),
        existing_server_default=sa.text("0"),
        server_default=None,
        nullable=True,
    )
    op.create_check_constraint(
        op.f(CHECK_ISS), "tax_assessments", "total_iss IS NOT NULL OR status = 'pending'"
    )


def downgrade() -> None:
    sem_iss = (
        op.get_bind()
        .execute(sa.text("select count(*) from tax_assessments where total_iss is null"))
        .scalar_one()
    )
    if sem_iss:
        raise RuntimeError(
            f"{sem_iss} apuração(ões) com ISS indeterminado em tax_assessments: o esquema anterior não "
            "as representa sem inventar ISS zero; corrija a fatura e reconsolide, ou remova, antes do "
            "downgrade"
        )
    op.drop_constraint(op.f(CHECK_ISS), "tax_assessments", type_="check")
    op.alter_column(
        "tax_assessments",
        "total_iss",
        existing_type=sa.Numeric(precision=15, scale=2),
        server_default=sa.text("0"),
        nullable=False,
    )
    op.drop_table(TABELA)
