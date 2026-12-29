"""fim da nota em EPEC nunca registrada e prazo da FS-DA

Revision ID: 0106
Revises: 0100
Create Date: 2026-12-29

`documentos_contingencia.epec_ausente_desde` (anulável): o primeiro 217 da consulta da nota cujo EPEC ficou sem registro
(`app.api.v2.contingencia`). O que já estava gravado fica nulo, e a contagem começa na próxima consulta.

A NF-e em FS-DA (`tpEmis` 5) era gravada sem prazo. São 168 horas da emissão (Ajuste SINIEF 07/05, cláusula décima primeira,
§ 7º), e a linha antiga passa a tê-lo.

O downgrade não recusa: apaga a coluna e volta a FS-DA a ficar sem prazo, como a versão anterior a grava.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0106"
down_revision: str | None = "0100"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FSDA = "modelo = '55' AND tp_emis = '5'"


def upgrade() -> None:
    op.add_column(
        "documentos_contingencia",
        sa.Column("epec_ausente_desde", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        "UPDATE documentos_contingencia SET prazo_transmissao = emitido_em + interval '168 hours' "
        f"WHERE {FSDA} AND prazo_transmissao IS NULL"
    )


def downgrade() -> None:
    op.execute(f"UPDATE documentos_contingencia SET prazo_transmissao = NULL WHERE {FSDA}")
    op.drop_column("documentos_contingencia", "epec_ausente_desde")
