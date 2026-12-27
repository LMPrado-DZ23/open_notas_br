"""Índice da chave que o documento substitui (`infCteSub/chCte`, `gSub/ch*`)

O impresso da original pergunta se há substituta autorizada. A chave só existe dentro do XML assinado; o índice de
expressão a acha sem coluna nova e vale para o que já estava gravado. É parcial: o documento que não substitui nada fica
fora. A criação lê os XML gravados e segura as escritas de `fiscal_documents` enquanto roda.

Revision ID: 0098
Revises: 0084
"""

from __future__ import annotations

from alembic import op

revision: str = "0098"
down_revision: str | None = "0084"
branch_labels: str | None = None
depends_on: str | None = None

INDICE = "ix_fiscal_documents_chave_substituida"
#: A mesma expressão de `app.db.models.invoice.CHAVE_SUBSTITUIDA`: o PostgreSQL só usa o índice se forem iguais.
CHAVE = "substring(xml_assinado, 'Sub><ch[A-Za-z0-9]+>([0-9A-Z]{44})<')"


def upgrade() -> None:
    op.execute(
        f"CREATE INDEX {INDICE} ON fiscal_documents (tenant_id, ({CHAVE})) WHERE {CHAVE} IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_index(INDICE, table_name="fiscal_documents")
