"""NF-e e NFC-e: protocolo de evento, de inutilização e de documento recebido com 17 posições

Revision ID: 0089
Revises: 0091
Create Date: 2026-12-27

O `TProt` da NF-e e da NFC-e é `[0-9]{15}|[0-9]{17}` (`tiposBasico_v4.00.xsd` e `tiposBasico_v1.03.xsd` dos eventos; NT
2026.011-RTC v1.01, P24), e a SEFAZ-SP adota as 17 posições na NFC-e (NT 2025.002-RTC v1.62). Com `VARCHAR(16)` o evento
registrado não caberia na linha dele, nem o `procNFe` recebido na distribuição.

Só alarga três colunas: no PostgreSQL não reescreve a tabela nem muda linha, e o código anterior continua válido durante o
deploy. O downgrade é recusado pelo banco se já houver protocolo de 17 posições: cortá-lo apagaria a prova.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0089"
down_revision: str | None = "0091"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: (tabela, coluna, tamanho anterior).
COLUNAS = (
    ("nfe_eventos", "protocolo_evento", 16),
    ("nfe_inutilizacoes", "protocolo", 15),
    ("documentos_recebidos", "protocolo", 15),
)


def upgrade() -> None:
    for tabela, coluna, antes in COLUNAS:
        op.alter_column(
            tabela,
            coluna,
            type_=sa.String(length=17),
            existing_type=sa.String(length=antes),
            existing_nullable=True,
        )


def downgrade() -> None:
    for tabela, coluna, antes in COLUNAS:
        op.alter_column(
            tabela,
            coluna,
            type_=sa.String(length=antes),
            existing_type=sa.String(length=17),
            existing_nullable=True,
        )
