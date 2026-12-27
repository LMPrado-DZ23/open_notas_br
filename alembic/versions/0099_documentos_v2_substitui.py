"""índice da cadeia de `substitui_referencia` em `documentos_v2` (uma venda, uma nota)

Revision ID: 0099
Revises: 0084
Create Date: 2026-12-27

A venda é a cadeia de `substitui_referencia`, lida em toda emissão que substitui e em toda leitura de documento autorizado
(`app.contrato_v2.venda`). Sem o índice, cada nível da cadeia varria a tabela inteira. `CONCURRENTLY`: não bloqueia a
escrita, e por isso corre fora de transação.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0099"
down_revision: str | None = "0084"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDICE = "ix_documentos_v2_tenant_modelo_substitui"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDICE} "
            "ON documentos_v2 (tenant_id, modelo, substitui_referencia)"
        )


def downgrade() -> None:
    op.execute(f"DROP INDEX IF EXISTS {INDICE}")
