"""apuração pendente: total de tributos nulo quando o IBS/CBS de alguma fatura não foi calculado

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-12

- `tax_assessments.total_tributos` passa a aceitar `NULL` e perde o `server_default` 0. A apuração com
  fatura cujo IBS/CBS não pôde ser calculado (ano sem alíquota de referência ou outra recusa do motor)
  fica com `status = 'pending'` e total nulo: gravar 0,00, ou a soma só das outras faturas, faria o
  número ser lido como valor apurado e virar guia. O default sai porque, com ele, o ORM omite o `None`
  no INSERT e o banco grava 0 no lugar.
- CHECK `ck_tax_assessments_total_tributos_pendente`: total nulo se, e só se, a apuração está pendente.

O status é texto sem CHECK (`native_enum=False`): `'pending'` não exige mudança de tipo.

Não reclassifica apuração já gravada: as que fecharam com tributo subdeclarado por erro de cálculo continuam
`closed` até serem reconsolidadas (ver `docs/REFERENCIAS.md`).

O downgrade **recusa** quando há apuração pendente: o esquema anterior não tem como representá-la sem
inventar um total zero, que é exatamente o defeito que esta migration fecha. Reconsolide ou remova as
pendentes antes de descer.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECK = "ck_tax_assessments_total_tributos_pendente"


def upgrade() -> None:
    op.alter_column(
        "tax_assessments",
        "total_tributos",
        existing_type=sa.Numeric(precision=15, scale=2),
        existing_server_default=sa.text("0"),
        server_default=None,
        nullable=True,
    )
    op.create_check_constraint(
        op.f(CHECK), "tax_assessments", "(status = 'pending') = (total_tributos IS NULL)"
    )


def downgrade() -> None:
    pendentes = (
        op.get_bind()
        .execute(sa.text("select count(*) from tax_assessments where status = 'pending'"))
        .scalar_one()
    )
    if pendentes:
        raise RuntimeError(
            f"{pendentes} apuração(ões) pendente(s) em tax_assessments: o esquema anterior não as "
            "representa sem inventar total zero; reconsolide ou remova as pendentes antes do downgrade"
        )
    op.drop_constraint(op.f(CHECK), "tax_assessments", type_="check")
    op.alter_column(
        "tax_assessments",
        "total_tributos",
        existing_type=sa.Numeric(precision=15, scale=2),
        server_default=sa.text("0"),
        nullable=False,
    )
