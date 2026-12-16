"""regularização da NFC-e off-line pelo worker: reserva por prazo e aviso de prazo vencido

Revision ID: 0075
Revises: 0056
Create Date: 2026-12-15

Duas colunas em `documentos_contingencia`, as duas anuláveis (linha antiga continua válida):

- `proxima_tentativa`: até quando a linha está reservada por um worker, ou quando a próxima tentativa pode sair
  (espera crescente). O worker grava e faz commit **antes** da rede, como na entrega de webhook: nada fica travado
  durante o envio, e o worker que cai devolve o item quando o prazo passa;
- `prazo_avisado_em`: quando o aviso `contingencia.prazo_vencido` saiu; o aviso não se repete.

O índice parcial atende a varredura do worker (modelo 65, off-line, ainda sem autorização).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0075"
down_revision: str | None = "0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELA = "documentos_contingencia"
INDICE = "ix_documentos_contingencia_regularizacao"


def upgrade() -> None:
    op.add_column(TABELA, sa.Column("proxima_tentativa", sa.DateTime(timezone=True)))
    op.add_column(TABELA, sa.Column("prazo_avisado_em", sa.DateTime(timezone=True)))
    op.create_index(
        INDICE,
        TABELA,
        ["proxima_tentativa"],
        postgresql_where=sa.text(
            "modelo = '65' AND tp_emis = '9' AND status IN ('pendente', 'sem_confirmacao')"
        ),
    )


def downgrade() -> None:
    op.drop_index(INDICE, table_name=TABELA)
    op.drop_column(TABELA, "prazo_avisado_em")
    op.drop_column(TABELA, "proxima_tentativa")
