"""prova da manifestação do destinatário: `nfe_manifestacoes.proc_evento`

Revision ID: 0081
Revises: 0068
Create Date: 2026-12-23

Coluna nova e nula: o `procEventoNFe` (evento assinado e `retEvento`) que prova o registro (ONB-031 e ONB-222). O que já
está gravado fica com ela nula e continua valendo pelo `cStat` e pelo protocolo; o código anterior a ignora.

O downgrade **recusa** quando há prova gravada: o retorno do autorizador não existe em outro lugar.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0081"
down_revision: str | None = "0068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("nfe_manifestacoes", sa.Column("proc_evento", sa.Text(), nullable=True))


def downgrade() -> None:
    provas = (
        op.get_bind()
        .execute(sa.text("select count(*) from nfe_manifestacoes where proc_evento is not null"))
        .scalar_one()
    )
    if provas:
        raise RuntimeError(
            f"downgrade recusado: nfe_manifestacoes tem {provas} prova(s) de registro que só existem ali"
        )
    op.drop_column("nfe_manifestacoes", "proc_evento")
