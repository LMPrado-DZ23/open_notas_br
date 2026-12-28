"""índices da venda em `documentos_v2` e `invoices` (uma venda, uma nota)

Revision ID: 0099
Revises: 0089
Create Date: 2026-12-27

A venda é a cadeia de `substitui_referencia`, lida em toda emissão que substitui e em toda leitura de documento autorizado
(`app.contrato_v2.venda`). Sem o índice, cada nível da cadeia varria a tabela inteira. A NFS-e segue também a fatura que
substituiu outra (`payload.substitui_invoice_id`): o índice dela é parcial, e a fatura que não substitui nada fica fora.

`CONCURRENTLY`: não bloqueia a escrita, e por isso corre fora de transação. Interrompida, a criação deixa um índice
inválido com este nome, que não serve à consulta e custa a cada escrita; por isso a migration apaga o que houver antes de
criar, e basta rodá-la de novo.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0099"
down_revision: str | None = "0089"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDICES = {
    "ix_documentos_v2_tenant_modelo_substitui": (
        "documentos_v2 (tenant_id, modelo, substitui_referencia)"
    ),
    "ix_invoices_tenant_substitui": (
        "invoices (tenant_id, (payload ->> 'substitui_invoice_id')) "
        "WHERE payload ->> 'substitui_invoice_id' IS NOT NULL"
    ),
}


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for indice, definicao in INDICES.items():
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {indice}")
            op.execute(f"CREATE INDEX CONCURRENTLY {indice} ON {definicao}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for indice in INDICES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {indice}")
