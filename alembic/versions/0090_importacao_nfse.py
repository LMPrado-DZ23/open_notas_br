"""importação em lote da NFS-e do contrato v2, com prévia

Revision ID: 0090
Revises: 0089
Create Date: 2026-12-26

`importacoes` (o arquivo, a prévia e a fila) e `importacao_linhas`. Só tabelas novas: nada do que existe muda.

A descida apaga as duas. As notas ficam em `documentos_v2`, mas a linha confirmada e ainda não emitida só existe aqui:
com importação em andamento a descida é recusada.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0090"
down_revision: str | None = "0089"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json(nome: str, *, nulo: bool = False) -> sa.Column:
    return sa.Column(nome, postgresql.JSONB(astext_type=sa.Text()), nullable=nulo)


def _hora(nome: str) -> sa.Column:
    return sa.Column(nome, sa.DateTime(timezone=True))


def _criacao() -> list[sa.Column]:
    return [
        sa.Column(nome, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)
        for nome in ("created_at", "updated_at")
    ]


def upgrade() -> None:
    op.create_table(
        "importacoes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("consumidor_id", sa.Uuid()),
        sa.Column("vinculo_id", sa.Uuid()),
        sa.Column("solicitante", sa.String(16), nullable=False),
        sa.Column("modelo", sa.String(20), nullable=False),
        sa.Column("ambiente", sa.String(12), nullable=False),
        _json("emitente"),
        sa.Column("municipio", sa.String(7), nullable=False),
        sa.Column("nome_arquivo", sa.String(255), nullable=False),
        sa.Column("arquivo_sha256", sa.String(64), nullable=False),
        sa.Column("formato", sa.String(3), nullable=False),
        sa.Column("codificacao", sa.String(10), nullable=False),
        sa.Column("separador", sa.String(1), nullable=False),
        _json("colunas"),
        _json("colunas_ignoradas"),
        sa.Column("linhas_em_branco", sa.Integer(), nullable=False),
        sa.Column("hash_previa", sa.String(64), nullable=False),
        sa.Column("total_linhas", sa.Integer(), nullable=False),
        sa.Column("validas", sa.Integer(), nullable=False),
        sa.Column("valor_total_cents", sa.BigInteger(), nullable=False),
        sa.Column("estado", sa.String(10), server_default="previa", nullable=False),
        _hora("expira_em"),
        _hora("confirmada_em"),
        _hora("concluida_em"),
        sa.Column("processador", sa.Uuid()),
        _hora("travada_ate"),
        _hora("retomar_em"),
        _hora("atendida_em"),
        *_criacao(),
        sa.PrimaryKeyConstraint("id", name="pk_importacoes"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_importacoes_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["consumidor_id"],
            ["consumidores.id"],
            name="fk_importacoes_consumidor_id_consumidores",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["vinculo_id"],
            ["vinculos_consumidor.id"],
            name="fk_importacoes_vinculo_id_vinculos_consumidor",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "estado IN ('previa', 'confirmada', 'concluida', 'expirada')",
            name=op.f("ck_importacoes_estado"),
        ),
    )
    op.create_index("ix_importacoes_tenant", "importacoes", ["tenant_id", "created_at"])
    op.create_index(
        "ix_importacoes_abertas",
        "importacoes",
        ["estado", "tenant_id"],
        postgresql_where=sa.text("estado IN ('previa', 'confirmada')"),
    )
    op.create_table(
        "importacao_linhas",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("importacao_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("linha", sa.Integer(), nullable=False),
        sa.Column("referencia", sa.String(64)),
        sa.Column("situacao", sa.String(12), nullable=False),
        sa.Column("valor_cents", sa.BigInteger()),
        sa.Column("hash_pedido", sa.String(64)),
        sa.Column("ja_existia", sa.Boolean(), nullable=False),
        _json("celulas", nulo=True),
        _json("erros"),
        sa.Column("tentativas", sa.Integer(), server_default=sa.text("0"), nullable=False),
        *_criacao(),
        sa.PrimaryKeyConstraint("id", name="pk_importacao_linhas"),
        sa.ForeignKeyConstraint(
            ["importacao_id"],
            ["importacoes.id"],
            name="fk_importacao_linhas_importacao_id_importacoes",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_importacao_linhas_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "situacao IN ('recusada', 'valida', 'na_fila', 'enviada', 'nao_emitida')",
            name=op.f("ck_importacao_linhas_situacao"),
        ),
        sa.UniqueConstraint("importacao_id", "linha", name="uq_importacao_linhas_linha"),
    )
    op.create_index(
        "ix_importacao_linhas_situacao", "importacao_linhas", ["importacao_id", "situacao", "linha"]
    )
    op.create_index("ix_importacao_linhas_tenant", "importacao_linhas", ["tenant_id"])


def downgrade() -> None:
    # A 0098, logo acima, apaga o índice fora de transação. A versão dela é confirmada aqui: numa recusa daqui para baixo, o
    # banco fica na 0090, e a próxima subida refaz o índice; sem isso, ficaria na 0098 sem ele.
    with op.get_context().autocommit_block():
        pass
    op.execute("LOCK TABLE importacoes IN ACCESS EXCLUSIVE MODE")
    abertas = (
        op.get_bind()
        .execute(sa.text("SELECT count(*) FROM importacoes WHERE estado = 'confirmada'"))
        .scalar_one()
    )
    if abertas:
        raise RuntimeError(
            f"{abertas} importação(ões) em andamento: as linhas ainda não emitidas só existem aqui. Espere o worker "
            "concluir antes de desfazer a 0090"
        )
    op.drop_table("importacao_linhas")
    op.drop_table("importacoes")
