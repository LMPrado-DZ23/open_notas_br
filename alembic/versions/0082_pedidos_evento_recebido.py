"""pedido de evento sobre documento recebido, instante do último envio de cada evento e índice da trilha por recurso

Revision ID: 0082
Revises: 0081
Create Date: 2026-12-23

Só tabela nova e vazia: `pedidos_evento_recebido` liga a `idempotencia` do pedido (ONB-040) ao evento do tomador em
`eventos_recebido`. O evento registrado pela v1 não precisa de linha aqui.

`ultimo_envio_em` (anulável) em `nfe_eventos` e `eventos_recebido`: quando começou o último envio, por qualquer rota
(`app.core.retorno_de_evento`). Na linha já gravada e sem prova não se sabe quando foi o último envio da versão anterior, só que
não foi depois desta migration: ela recebe este instante, e a consulta espera a janela inteira antes de a dar por ausente. A linha
com prova fica nula, porque nada mais se decide sobre ela.

`ix_auditoria_eventos_tenant_recurso`: a trilha de uma chave era lida pelo índice da empresa inteira. A criação bloqueia a
gravação da trilha enquanto dura.

O downgrade **recusa** quando há pedido: sem ele, repetir o pedido deixaria de ser reconhecido. A coluna e o índice saem sem
recusa: a versão anterior não os lê.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0082"
down_revision: str | None = "0081"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELA = "pedidos_evento_recebido"
TABELAS_DE_EVENTO = ("nfe_eventos", "eventos_recebido")
COLUNA = "ultimo_envio_em"
INDICE = "ix_auditoria_eventos_tenant_recurso"


def upgrade() -> None:
    op.create_table(
        TABELA,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("documento_recebido_id", sa.Uuid(), nullable=False),
        sa.Column("tipo", sa.String(length=30), nullable=False),
        sa.Column("idempotencia", sa.String(length=64), nullable=False),
        sa.Column("hash_pedido", sa.String(length=64), nullable=False),
        sa.Column("detalhe", sa.Text(), nullable=False),
        sa.Column("estado", sa.String(length=30), nullable=False),
        sa.Column("evento_id", sa.Uuid(), nullable=False),
        sa.Column("rejeicao", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_pedidos_evento_recebido_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["documento_recebido_id"],
            ["documentos_recebidos.id"],
            name="fk_pedidos_evento_recebido_documento",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["evento_id"],
            ["eventos_recebido.id"],
            name=op.f("fk_pedidos_evento_recebido_evento_id_eventos_recebido"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pedidos_evento_recebido")),
        sa.UniqueConstraint(
            "documento_recebido_id",
            "idempotencia",
            name="uq_pedidos_evento_recebido_documento_idempotencia",
        ),
    )
    # O índice vem antes: o `add_column` tranca as tabelas de evento até para leitura até o fim da transação.
    op.create_index(INDICE, "auditoria_eventos", ["tenant_id", "recurso_id"])
    for tabela in TABELAS_DE_EVENTO:
        op.add_column(tabela, sa.Column(COLUNA, sa.DateTime(timezone=True), nullable=True))
        op.execute(f"update {tabela} set {COLUNA} = clock_timestamp() where proc_evento is null")


def downgrade() -> None:
    linhas = op.get_bind().execute(sa.text(f"select count(*) from {TABELA}")).scalar_one()
    if linhas:
        raise RuntimeError(
            f"downgrade recusado: {TABELA} tem {linhas} pedido(s); sem eles a repetição não é reconhecida"
        )
    op.drop_index(INDICE, table_name="auditoria_eventos")
    for tabela in TABELAS_DE_EVENTO:
        op.drop_column(tabela, COLUNA)
    op.drop_table(TABELA)
