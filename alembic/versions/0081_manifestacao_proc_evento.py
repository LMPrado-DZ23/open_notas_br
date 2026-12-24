"""prova e intenção da manifestação do destinatário em `nfe_manifestacoes`

Revision ID: 0081
Revises: 0068
Create Date: 2026-12-23

- `proc_evento`: o `procEventoNFe` (evento assinado e `retEvento`) que prova o registro (ONB-031 e ONB-222). O que já
  está gravado fica com ela nula e continua valendo pelo `cStat` e pelo protocolo;
- `enviado_em`: a hora do envio, que ordena a vigência. O que já existe recebe o `created_at`;
- `sequencia_declarada`: a sequência que o destinatário pediu com a anterior em 573;
- a chave única passa a incluir o `ambiente`: homologação não gasta a sequência da produção;
- `cstat` passa a aceitar nulo e `reservado_ate` é nova: a intenção é gravada antes da rede, como em `eventos_recebido`.

O downgrade **recusa** quando há prova gravada, que não existe em outro lugar, ou tentativa sem desfecho, que pode já
estar registrada no autorizador. A mesma sequência nos dois ambientes também a impede, pela chave única.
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
UNICA = "uq_nfe_manifestacoes_evento"


def upgrade() -> None:
    op.add_column(TABELA, sa.Column("proc_evento", sa.Text(), nullable=True))
    op.add_column(TABELA, sa.Column("reservado_ate", sa.DateTime(timezone=True), nullable=True))
    op.alter_column(TABELA, "cstat", existing_type=sa.String(length=4), nullable=True)
    op.add_column(
        TABELA,
        sa.Column(
            "enviado_em",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.execute(sa.text(f"update {TABELA} set enviado_em = created_at"))
    op.add_column(
        TABELA,
        sa.Column(
            "sequencia_declarada", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )
    op.drop_constraint(UNICA, TABELA, type_="unique")
    op.create_unique_constraint(
        UNICA, TABELA, ["tenant_id", "chave", "ambiente", "tipo_evento", "sequencia"]
    )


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
    op.drop_constraint(UNICA, TABELA, type_="unique")
    op.create_unique_constraint(UNICA, TABELA, ["tenant_id", "chave", "tipo_evento", "sequencia"])
    op.drop_column(TABELA, "sequencia_declarada")
    op.drop_column(TABELA, "enviado_em")
    op.alter_column(TABELA, "cstat", existing_type=sa.String(length=4), nullable=False)
    op.drop_column(TABELA, "reservado_ate")
    op.drop_column(TABELA, "proc_evento")
