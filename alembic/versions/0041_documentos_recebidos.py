"""documentos recebidos por chave e distribuição DF-e da NF-e nas tabelas por interessado

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-12

Duas coisas do bloco "Recebidas e tomadas", numa migration só:

1. `dfe_distribuicao_controle` e `dfe_distribuicao_documentos` (0036) passam a aceitar `documento = 'nfe'`. O
   NSU da NF-e tem o mesmo escopo do MDF-e — tenant + CNPJ interessado + ambiente (NT 2014.002 v1.40 §3.4) —, e
   a espera persistida (`proxima_consulta_em`) é a que a §3.5 e a §3.11.4 exigem. Só o CHECK muda: nada é
   copiado nem apagado. As tabelas por tenant da 0020 continuam com o `/v1/nfe/dfe`;
2. `documentos_recebidos` — uma linha por chave no escopo tenant + modelo + interessado + ambiente, que o
   resumo cria e a nota completa ou o evento atualizam. Já nasce aceitando `cte`, `mdfe` e `nfse` (direção
   `tomado`) e chave de 50 posições, para os próximos tipos entrarem sem migration destrutiva.

O downgrade **recusa** quando há documento recebido gravado ou distribuição de NF-e nas tabelas da 0036: é XML
fiscal de terceiro que o destinatário tem de guardar, e o esquema anterior não o representa. Sem dado, desfaz
as duas coisas.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELA = "documentos_recebidos"
DISTRIBUICAO = ("dfe_distribuicao_controle", "dfe_distribuicao_documentos")


def _check_documento(tabela: str, valores: str) -> None:
    nome = op.f(f"ck_{tabela}_documento")
    op.drop_constraint(nome, tabela, type_="check")
    op.create_check_constraint(nome, tabela, f"documento IN ({valores})")


def upgrade() -> None:
    for tabela in DISTRIBUICAO:
        _check_documento(tabela, "'mdfe','nfe'")

    op.create_table(
        TABELA,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("modelo", sa.String(length=8), nullable=False),
        sa.Column("direcao", sa.String(length=8), nullable=False),
        sa.Column("cnpj", sa.String(length=14), nullable=False),
        sa.Column("ambiente", sa.String(length=1), nullable=False),
        sa.Column("chave", sa.String(length=50), nullable=False),
        sa.Column("nsu", sa.String(length=15), nullable=False),
        sa.Column("tipo", sa.String(length=10), nullable=False),
        sa.Column("situacao", sa.String(length=12), nullable=False),
        sa.Column("emitente_documento", sa.String(length=14), nullable=True),
        sa.Column("emitente_nome", sa.String(length=60), nullable=True),
        sa.Column("emissao", sa.DateTime(timezone=True), nullable=True),
        sa.Column("valor", sa.Numeric(precision=15, scale=2), nullable=True),
        sa.Column("protocolo", sa.String(length=15), nullable=True),
        sa.Column("autorizado_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("manifestacao", sa.String(length=16), nullable=True),
        sa.Column("manifestacao_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("xml_resumo", sa.Text(), nullable=True),
        sa.Column("xml_completo", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "modelo IN ('nfe', 'cte', 'mdfe', 'nfse')", name=op.f("ck_documentos_recebidos_modelo")
        ),
        sa.CheckConstraint(
            "direcao IN ('recebido', 'tomado')", name=op.f("ck_documentos_recebidos_direcao")
        ),
        sa.CheckConstraint("ambiente IN ('1','2')", name=op.f("ck_documentos_recebidos_ambiente")),
        sa.CheckConstraint(
            "tipo IN ('resumo', 'completo')", name=op.f("ck_documentos_recebidos_tipo")
        ),
        sa.CheckConstraint(
            "situacao IN ('autorizada', 'denegada', 'cancelada')",
            name=op.f("ck_documentos_recebidos_situacao"),
        ),
        sa.CheckConstraint(
            "manifestacao IS NULL OR manifestacao IN "
            "('ciencia', 'confirmacao', 'desconhecimento', 'nao_realizada')",
            name=op.f("ck_documentos_recebidos_manifestacao"),
        ),
        sa.CheckConstraint(
            "(tipo = 'resumo' AND xml_resumo IS NOT NULL) OR "
            "(tipo = 'completo' AND xml_completo IS NOT NULL)",
            name=op.f("ck_documentos_recebidos_conteudo"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_documentos_recebidos_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documentos_recebidos")),
        sa.UniqueConstraint(
            "tenant_id",
            "modelo",
            "cnpj",
            "ambiente",
            "chave",
            name="uq_documentos_recebidos_escopo_chave",
        ),
    )
    op.create_index(
        "ix_documentos_recebidos_tenant_nsu", TABELA, ["tenant_id", "modelo", "nsu", "id"]
    )
    op.create_index(
        "ix_documentos_recebidos_tenant_emissao", TABELA, ["tenant_id", "modelo", "emissao"]
    )
    op.create_index("ix_documentos_recebidos_tenant_chave", TABELA, ["tenant_id", "chave"])


def downgrade() -> None:
    conexao = op.get_bind()
    recebidos = conexao.execute(sa.text(f"select count(*) from {TABELA}")).scalar_one()
    distribuidos = sum(
        conexao.execute(
            sa.text(f"select count(*) from {tabela} where documento = 'nfe'")
        ).scalar_one()
        for tabela in DISTRIBUICAO
    )
    if recebidos or distribuidos:
        raise RuntimeError(
            f"{recebidos} documento(s) recebido(s) e {distribuidos} linha(s) de distribuição da NF-e "
            "gravados: é XML fiscal de terceiro que o destinatário guarda, e o esquema anterior não o "
            "representa; exporte e remova antes do downgrade"
        )
    op.drop_index("ix_documentos_recebidos_tenant_chave", table_name=TABELA)
    op.drop_index("ix_documentos_recebidos_tenant_emissao", table_name=TABELA)
    op.drop_index("ix_documentos_recebidos_tenant_nsu", table_name=TABELA)
    op.drop_table(TABELA)
    for tabela in DISTRIBUICAO:
        _check_documento(tabela, "'mdfe'")
