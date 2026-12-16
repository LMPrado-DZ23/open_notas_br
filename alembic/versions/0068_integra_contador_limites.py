"""Integra Contador: teto e orçamento por tenant (D37), uso por janela e token selado do procurador

Revision ID: 0068
Revises: 0051
Create Date: 2026-12-15

Só tabelas novas e vazias (ADR 0042): nenhuma tabela existente muda, então o upgrade é seguro com qualquer volume
de dados e o código anterior continua válido durante o deploy.

1. `integra_contador_limites`: teto de requisições, orçamento e percentual do aviso, um por tenant;
2. `integra_contador_uso`: requisições e custo estimado por janela (dia ou mês), contados antes de cada pedido;
3. `integra_contador_procuradores`: token do Autentica Procurador selado, com a validade informada pelo Serpro;
4. `integra_contador_operacoes.autor`: coluna nova e nula (o procurador da operação); linha antiga fica nula, que
   é o que ela era (o contratante), e o código anterior a ignora.

O downgrade **recusa** quando há uso contado ou operação feita por procurador: desfazer apagaria o registro do que foi gasto na janela, e o teto
voltaria a deixar passar o que já foi consumido. Limites e tokens são reconstituíveis (o dono grava de novo; o
procurador reenvia o termo). Vazias, desfaz tudo.

O número 0068 e o `down_revision` 0051 são provisórios: o integrador religa a cadeia na mescla.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0068"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELAS = ("integra_contador_procuradores", "integra_contador_uso", "integra_contador_limites")


def _base(tabela: str, *, datas: bool = True) -> list[sa.SchemaItem]:
    colunas: list[sa.SchemaItem] = [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f(f"fk_{tabela}_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{tabela}")),
    ]
    if datas:
        colunas += [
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
        ]
    return colunas


def upgrade() -> None:
    op.create_table(
        "integra_contador_limites",
        *_base("integra_contador_limites"),
        sa.Column("janela", sa.String(length=3), nullable=False),
        sa.Column("teto_requisicoes", sa.Integer(), nullable=False),
        sa.Column("orcamento_centavos", sa.Integer(), nullable=False),
        sa.Column("aviso_percentual", sa.Integer(), nullable=False),
        sa.UniqueConstraint("tenant_id", name="uq_integra_contador_limites_tenant"),
        sa.CheckConstraint(
            "janela in ('dia', 'mes')", name=op.f("ck_integra_contador_limites_janela_valida")
        ),
        sa.CheckConstraint(
            "teto_requisicoes >= 0", name=op.f("ck_integra_contador_limites_teto_nao_negativo")
        ),
        sa.CheckConstraint(
            "orcamento_centavos >= 0",
            name=op.f("ck_integra_contador_limites_orcamento_nao_negativo"),
        ),
        sa.CheckConstraint(
            "aviso_percentual between 1 and 100",
            name=op.f("ck_integra_contador_limites_aviso_percentual_valido"),
        ),
    )
    op.create_table(
        "integra_contador_uso",
        *_base("integra_contador_uso", datas=False),
        sa.Column("inicio", sa.Date(), nullable=False),
        sa.Column("requisicoes", sa.Integer(), nullable=False),
        sa.Column("custo_centavos", sa.Integer(), nullable=False),
        sa.UniqueConstraint("tenant_id", "inicio", name="uq_integra_contador_uso_janela"),
    )
    op.create_table(
        "integra_contador_procuradores",
        *_base("integra_contador_procuradores"),
        sa.Column("procurador", sa.String(length=14), nullable=False),
        sa.Column("token_selado", sa.LargeBinary(), nullable=False),
        sa.Column("expira_em", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "procurador", name="uq_integra_contador_procuradores_procurador"
        ),
    )
    op.add_column(
        "integra_contador_operacoes", sa.Column("autor", sa.String(length=14), nullable=True)
    )


def downgrade() -> None:
    conexao = op.get_bind()
    if conexao.execute(sa.text("select count(*) from integra_contador_uso")).scalar_one():
        raise RuntimeError(
            "downgrade da 0068 recusado: há uso contado em integra_contador_uso; desfazer apagaria o registro "
            "do que foi gasto na janela e o teto deixaria passar de novo"
        )
    if conexao.execute(
        sa.text("select count(*) from integra_contador_operacoes where autor is not null")
    ).scalar_one():
        raise RuntimeError(
            "downgrade da 0068 recusado: há operação feita por procurador; desfazer apagaria em nome de quem "
            "a declaração ou a guia foi pedida"
        )
    op.drop_column("integra_contador_operacoes", "autor")
    for tabela in TABELAS:
        op.drop_table(tabela)
