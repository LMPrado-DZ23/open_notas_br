"""prova e intenção da manifestação do destinatário em `nfe_manifestacoes`

Revision ID: 0081
Revises: 0068
Create Date: 2026-12-23

- `proc_evento`: o `procEventoNFe` (evento assinado e `retEvento`) que prova o registro (ONB-031 e ONB-222). O que já
  está gravado fica com ela nula e continua valendo pelo `cStat` e pelo protocolo;
- `cstat` passa a aceitar nulo e `reservado_ate` é nova: a intenção é gravada antes da rede, como em `eventos_recebido`.

O downgrade **recusa** quando há prova gravada, que não existe em outro lugar, ou tentativa sem desfecho, que pode já
estar registrada no autorizador.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0081"
down_revision: str | None = "0068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


TABELA = "nfe_manifestacoes"


def upgrade() -> None:
    op.add_column(TABELA, sa.Column("proc_evento", sa.Text(), nullable=True))
    op.add_column(TABELA, sa.Column("reservado_ate", sa.DateTime(timezone=True), nullable=True))
    op.alter_column(TABELA, "cstat", existing_type=sa.String(length=4), nullable=True)


def downgrade() -> None:
    presas = (
        op.get_bind()
        .execute(
            sa.text(f"select count(*) from {TABELA} where proc_evento is not null or cstat is null")
        )
        .scalar_one()
    )
    if presas:
        raise RuntimeError(
            f"downgrade recusado: {TABELA} tem {presas} linha(s) com prova de registro ou com tentativa sem desfecho"
        )
    op.alter_column(TABELA, "cstat", existing_type=sa.String(length=4), nullable=False)
    op.drop_column(TABELA, "reservado_ate")
    op.drop_column(TABELA, "proc_evento")
