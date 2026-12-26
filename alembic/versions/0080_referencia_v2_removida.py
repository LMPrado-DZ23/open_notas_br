"""contrato v2: a referência apagada de `documentos_v2` continua registrada como já recebida

Revision ID: 0080
Revises: 0068
Create Date: 2026-12-26

Só tabela nova e vazia mais um gatilho `AFTER DELETE` em `documentos_v2`: nenhuma linha existente muda, o upgrade é
seguro com qualquer volume e o código anterior continua válido durante o deploy.

O `404` do contrato v2 diz `pode_ter_sido_processada: false` quando a referência nunca chegou, e com isso o cliente
repete o pedido. Sem esta tabela, apagar o registro (expurgo, limpeza manual) faria uma referência já usada parecer
nunca vista. O gatilho fica no banco para valer também para o `DELETE` feito por fora do serviço, e guarda só ids:
conta, modelo, referência e a hora. Sem FK de conta de propósito: a linha sobrevive à remoção dela.

O downgrade **recusa** quando há linha: desfazer apagaria justamente essa memória. Vazia, desfaz.

O `down_revision` é a cabeça desta cópia; o integrador religa a cadeia na mescla.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0080"
down_revision: str | None = "0068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELA = "referencias_v2_removidas"
GATILHO = "trg_documentos_v2_removida"
FUNCAO = "documentos_v2_removida"


def upgrade() -> None:
    op.create_table(
        TABELA,
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("modelo", sa.String(length=20), nullable=False),
        sa.Column("referencia", sa.String(length=32), nullable=False),
        sa.Column(
            "removida_em",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id", "modelo", "referencia", name=op.f("pk_referencias_v2_removidas")
        ),
    )
    op.execute(
        f"""
        CREATE FUNCTION {FUNCAO}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO {TABELA} (tenant_id, modelo, referencia)
            VALUES (OLD.tenant_id, OLD.modelo, OLD.referencia)
            ON CONFLICT DO NOTHING;
            RETURN NULL;
        END
        $$
        """
    )
    op.execute(
        f"CREATE TRIGGER {GATILHO} AFTER DELETE ON documentos_v2 "
        f"FOR EACH ROW EXECUTE FUNCTION {FUNCAO}()"
    )


def downgrade() -> None:
    linhas = op.get_bind().execute(sa.text(f"select count(*) from {TABELA}")).scalar_one()
    if linhas:
        raise RuntimeError(
            f"downgrade recusado: {TABELA} tem {linhas} linha(s); apagá-las faria referência já usada "
            "parecer nunca recebida"
        )
    op.execute(f"DROP TRIGGER {GATILHO} ON documentos_v2")
    op.execute(f"DROP FUNCTION {FUNCAO}()")
    op.drop_table(TABELA)
