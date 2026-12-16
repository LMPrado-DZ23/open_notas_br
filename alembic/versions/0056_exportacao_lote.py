"""exportação de XML em lote e acesso delegado (V7 §10.9, ADR 0025)

Revision ID: 0056
Revises: 0048
Create Date: 2026-12-15

- `vinculos_consumidor` ganha `expira_em` (prazo do vínculo) e `delegacao` (acesso delegado do contador: documentos,
  direções e janela). Dois `CHECK` amarram o acesso delegado a leitura e exportação: com `delegacao`, nenhum escopo de
  escrita (`emissao`, `eventos`, `recebidos`); sem `delegacao`, nada de `exportacao`. As colunas nascem nulas: todo
  vínculo existente continua igual (sem prazo, sem delegação).
- `exportacoes`, `exportacao_itens` e `exportacao_partes`: o pedido, o manifesto e o ZIP guardado em partes.

O downgrade **recusa** se houver exportação ou vínculo com prazo ou delegação: desfazer apagaria pedido, cópia e
restrição de acesso sem rastro — e um vínculo delegado sem a coluna `delegacao` viraria acesso amplo.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0056"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ESTADOS = "'pendente', 'processando', 'concluida', 'falhou', 'cancelada', 'expirada'"


def _uuid(nome: str, *, nulo: bool = False) -> sa.Column:
    return sa.Column(nome, sa.Uuid(), nullable=nulo)


def upgrade() -> None:
    op.add_column("vinculos_consumidor", sa.Column("expira_em", sa.DateTime(timezone=True)))
    op.add_column(
        "vinculos_consumidor", sa.Column("delegacao", postgresql.JSONB(astext_type=sa.Text()))
    )
    op.create_check_constraint(
        op.f("ck_vinculos_consumidor_delegacao_somente_leitura"),
        "vinculos_consumidor",
        "delegacao IS NULL OR NOT (escopos ?| array['emissao', 'eventos', 'recebidos'])",
    )
    op.create_check_constraint(
        op.f("ck_vinculos_consumidor_exportacao_so_delegada"),
        "vinculos_consumidor",
        "delegacao IS NOT NULL OR NOT (escopos ? 'exportacao')",
    )

    op.create_table(
        "exportacoes",
        _uuid("id"),
        _uuid("tenant_id"),
        _uuid("consumidor_id", nulo=True),
        _uuid("vinculo_id", nulo=True),
        sa.Column("solicitante", sa.String(16), nullable=False),
        sa.Column("inicio", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fim", sa.DateTime(timezone=True), nullable=False),
        sa.Column("documentos", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("direcoes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("situacoes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("incluir_eventos", sa.Boolean(), nullable=False),
        sa.Column("hash_pedido", sa.String(64), nullable=False),
        sa.Column("estado", sa.String(12), server_default="pendente", nullable=False),
        sa.Column("etapa", sa.String(10), server_default="coleta", nullable=False),
        sa.Column("corte_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cursor", postgresql.JSONB(astext_type=sa.Text())),
        sa.Column("total_itens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("itens_processados", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("tentativas", sa.Integer(), server_default=sa.text("0"), nullable=False),
        _uuid("processador", nulo=True),
        sa.Column("travada_ate", sa.DateTime(timezone=True)),
        sa.Column("erro", sa.Text()),
        sa.Column("arquivo_bytes", sa.BigInteger()),
        sa.Column("arquivo_sha256", sa.String(64)),
        sa.Column("partes", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("contagem", postgresql.JSONB(astext_type=sa.Text())),
        sa.Column("concluida_em", sa.DateTime(timezone=True)),
        sa.Column("expira_em", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_exportacoes"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_exportacoes_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["consumidor_id"],
            ["consumidores.id"],
            name="fk_exportacoes_consumidor_id_consumidores",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["vinculo_id"],
            ["vinculos_consumidor.id"],
            name="fk_exportacoes_vinculo_id_vinculos_consumidor",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(f"estado IN ({ESTADOS})", name=op.f("ck_exportacoes_estado")),
        sa.CheckConstraint(
            "etapa IN ('coleta', 'montagem', 'fim')", name=op.f("ck_exportacoes_etapa")
        ),
        sa.CheckConstraint("fim >= inicio", name=op.f("ck_exportacoes_periodo")),
    )
    op.create_index(
        "uq_exportacoes_pedido_vigente",
        "exportacoes",
        ["tenant_id", "vinculo_id", "hash_pedido"],
        unique=True,
        postgresql_where=sa.text("estado IN ('pendente', 'processando', 'concluida')"),
        postgresql_nulls_not_distinct=True,
    )
    op.create_index("ix_exportacoes_tenant_created", "exportacoes", ["tenant_id", "created_at"])
    op.create_index(
        "ix_exportacoes_fila",
        "exportacoes",
        ["created_at"],
        postgresql_where=sa.text("estado IN ('pendente', 'processando')"),
    )
    op.create_index("ix_exportacoes_vinculo", "exportacoes", ["vinculo_id"])

    op.create_table(
        "exportacao_itens",
        _uuid("id"),
        _uuid("exportacao_id"),
        _uuid("tenant_id"),
        sa.Column("ordem", sa.Integer(), nullable=False),
        sa.Column("origem", sa.String(40), nullable=False),
        _uuid("origem_id"),
        sa.Column("coluna", sa.String(20), nullable=False),
        sa.Column("tipo", sa.String(10), nullable=False),
        sa.Column("documento", sa.String(8), nullable=False),
        sa.Column("direcao", sa.String(10), nullable=False),
        sa.Column("chave", sa.String(60)),
        sa.Column("evento", sa.String(30)),
        sa.Column("situacao", sa.String(12)),
        sa.Column("cstat", sa.String(4)),
        sa.Column("incluido", sa.Boolean()),
        sa.Column("nome", sa.String(160)),
        sa.Column("sha256", sa.String(64)),
        sa.Column("tamanho", sa.BigInteger()),
        sa.PrimaryKeyConstraint("id", name="pk_exportacao_itens"),
        sa.ForeignKeyConstraint(
            ["exportacao_id"],
            ["exportacoes.id"],
            name="fk_exportacao_itens_exportacao_id_exportacoes",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_exportacao_itens_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("exportacao_id", "ordem", name="uq_exportacao_itens_ordem"),
        sa.UniqueConstraint(
            "exportacao_id", "origem", "origem_id", "coluna", name="uq_exportacao_itens_origem"
        ),
        sa.CheckConstraint(
            "tipo IN ('documento', 'evento')", name=op.f("ck_exportacao_itens_tipo")
        ),
        sa.CheckConstraint(
            "direcao IN ('emitidos', 'recebidos')", name=op.f("ck_exportacao_itens_direcao")
        ),
    )
    op.create_index("ix_exportacao_itens_tenant", "exportacao_itens", ["tenant_id"])

    op.create_table(
        "exportacao_partes",
        _uuid("id"),
        _uuid("exportacao_id"),
        _uuid("tenant_id"),
        sa.Column("numero", sa.Integer(), nullable=False),
        sa.Column("dados", sa.LargeBinary(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_exportacao_partes"),
        sa.ForeignKeyConstraint(
            ["exportacao_id"],
            ["exportacoes.id"],
            name="fk_exportacao_partes_exportacao_id_exportacoes",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_exportacao_partes_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("exportacao_id", "numero", name="uq_exportacao_partes_numero"),
    )
    op.create_index("ix_exportacao_partes_tenant", "exportacao_partes", ["tenant_id"])


def _com_dado(conexao: sa.Connection) -> list[str]:
    consultas = {
        "exportacoes": "select exists (select 1 from exportacoes)",
        "vinculos_consumidor.expira_em/delegacao": (
            "select exists (select 1 from vinculos_consumidor "
            "where expira_em is not null or delegacao is not null)"
        ),
    }
    return [nome for nome, sql in consultas.items() if conexao.execute(sa.text(sql)).scalar()]


def downgrade() -> None:
    com_dado = _com_dado(op.get_bind())
    if com_dado:
        raise RuntimeError(
            "downgrade da 0056 recusado: há dado em "
            + ", ".join(com_dado)
            + "; o esquema anterior não representa exportação, prazo nem acesso delegado, e um vínculo delegado "
            "sem a coluna viraria acesso amplo"
        )
    op.drop_index("ix_exportacao_partes_tenant", table_name="exportacao_partes")
    op.drop_table("exportacao_partes")
    op.drop_index("ix_exportacao_itens_tenant", table_name="exportacao_itens")
    op.drop_table("exportacao_itens")
    op.drop_index("ix_exportacoes_vinculo", table_name="exportacoes")
    op.drop_index("ix_exportacoes_fila", table_name="exportacoes")
    op.drop_index("ix_exportacoes_tenant_created", table_name="exportacoes")
    op.drop_index("uq_exportacoes_pedido_vigente", table_name="exportacoes")
    op.drop_table("exportacoes")
    op.drop_constraint(
        op.f("ck_vinculos_consumidor_exportacao_so_delegada"), "vinculos_consumidor", type_="check"
    )
    op.drop_constraint(
        op.f("ck_vinculos_consumidor_delegacao_somente_leitura"),
        "vinculos_consumidor",
        type_="check",
    )
    op.drop_column("vinculos_consumidor", "delegacao")
    op.drop_column("vinculos_consumidor", "expira_em")
