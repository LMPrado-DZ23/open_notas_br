"""Índice da chave que o documento substitui (`infCteSub/chCte`, `gSub/ch*`)

O impresso da original pergunta se há substituta autorizada. A chave só existe dentro do XML assinado; o índice de
expressão a acha sem coluna nova e vale para o que já estava gravado. É parcial: o documento que não substitui nada fica
fora.

A criação lê todos os XML gravados e roda com `CONCURRENTLY`, fora de transação: não bloqueia escrita nem leitura em
`fiscal_documents`, e espera as transações abertas antes dela. Interrompida, deixa um índice inválido com este nome, que
não serve à consulta e custa a cada escrita; por isso a migration apaga o que houver antes de criar, e basta rodá-la de
novo.

Revision ID: 0098
Revises: 0089
"""

from __future__ import annotations

from alembic import op

revision: str = "0098"
down_revision: str | None = "0089"
branch_labels: str | None = None
depends_on: str | None = None

INDICE = "ix_fiscal_documents_chave_substituida"
#: A mesma expressão de `app.db.models.invoice.CHAVE_SUBSTITUIDA`: o PostgreSQL só usa o índice se forem iguais.
CHAVE = "substring(xml_assinado, 'Sub><ch[A-Za-z0-9]+>([^<]{1,60})<')"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDICE}")
        op.execute(
            f"CREATE INDEX CONCURRENTLY {INDICE} ON fiscal_documents (tenant_id, ({CHAVE})) "
            f"WHERE {CHAVE} IS NOT NULL"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDICE}")
