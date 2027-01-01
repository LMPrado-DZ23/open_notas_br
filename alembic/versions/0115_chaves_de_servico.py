"""serviços e chaves de serviço, origem das credenciais e troca de todas as credenciais de um consumidor

Revision ID: 0115
Revises: 0114
Create Date: 2027-01-01

Três tabelas novas e vazias e colunas anuláveis, sem valor presumido: credencial e chave que já existiam ficam com a origem nula
(desconhecida), e consumidor já suspenso, sem autor (vale como da plataforma). Nenhuma linha existente muda.

O downgrade **recusa** enquanto houver serviço ou troca registrada: desfazer apagaria a credencial em uso de quem administra e o
registro do que foi encerrado. A origem sai junto; depois de subir de novo, ela é desconhecida.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0115"
down_revision: str | None = "0114"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SERVICOS = "servicos"
CHAVES = "chaves_servico"
ENCERRAMENTOS = "encerramentos_credenciais"
CONSUMIDORES = "consumidores"
CREDENCIAIS = "credenciais_consumidor"
ORIGENS = (
    (CREDENCIAIS, "origem"),
    ("tenants", "api_key_origem"),
    ("chaves_tenant", "origem"),
    ("vinculos_consumidor", "chave_origem"),
    ("vinculos_consumidor", "autorizacao_origem"),
    (CONSUMIDORES, "webhook_origem"),
    ("tenants", "webhook_origem"),
)


def _datas() -> list[sa.Column]:
    return [
        sa.Column(nome, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)
        for nome in ("created_at", "updated_at")
    ]


def _fk(tabela: str, coluna: str, alvo: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [coluna], [f"{alvo}.id"], name=op.f(f"fk_{tabela}_{coluna}_{alvo}"), ondelete="CASCADE"
    )


def upgrade() -> None:
    op.create_table(
        SERVICOS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("nome", sa.String(120), nullable=False),
        sa.Column("criado_por", sa.String(120), nullable=False),
        *_datas(),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{SERVICOS}")),
        sa.UniqueConstraint("nome", name=op.f(f"uq_{SERVICOS}_nome")),
    )
    op.create_table(
        CHAVES,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("servico_id", sa.Uuid(), nullable=False),
        sa.Column("prefixo", sa.String(16), nullable=False),
        sa.Column("chave_hash", sa.String(64), nullable=False),
        sa.Column("criada_por", sa.String(120), nullable=False),
        sa.Column("expira_em", sa.DateTime(timezone=True)),
        sa.Column("revogada_em", sa.DateTime(timezone=True)),
        *_datas(),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{CHAVES}")),
        sa.UniqueConstraint("chave_hash", name=op.f(f"uq_{CHAVES}_chave_hash")),
        _fk(CHAVES, "servico_id", SERVICOS),
    )
    op.create_index(op.f(f"ix_{CHAVES}_servico_id"), CHAVES, ["servico_id"])
    op.create_table(
        ENCERRAMENTOS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("consumidor_id", sa.Uuid(), nullable=False),
        sa.Column("chave_hash", sa.String(64), nullable=False),
        sa.Column("impressao", sa.String(64), nullable=False),
        sa.Column("credencial_id", sa.Uuid(), nullable=False),
        sa.Column("resultado", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        *_datas(),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{ENCERRAMENTOS}")),
        sa.UniqueConstraint(
            "consumidor_id", "chave_hash", name="uq_encerramentos_credenciais_chave"
        ),
        _fk(ENCERRAMENTOS, "consumidor_id", CONSUMIDORES),
        _fk(ENCERRAMENTOS, "credencial_id", CREDENCIAIS),
    )

    op.add_column(CONSUMIDORES, sa.Column("suspenso_por", sa.String(16)))
    op.create_check_constraint(
        op.f(f"ck_{CONSUMIDORES}_suspenso_por"),
        CONSUMIDORES,
        "suspenso_por IN ('plataforma', 'servico')",
    )
    op.add_column(CONSUMIDORES, sa.Column("servico_id", sa.Uuid()))
    op.create_foreign_key(
        op.f(f"fk_{CONSUMIDORES}_servico_id_{SERVICOS}"),
        CONSUMIDORES,
        SERVICOS,
        ["servico_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(op.f(f"ix_{CONSUMIDORES}_servico_id"), CONSUMIDORES, ["servico_id"])
    op.add_column(CREDENCIAIS, sa.Column("primeiro_uso_em", sa.DateTime(timezone=True)))
    for tabela, coluna in ORIGENS:
        op.add_column(tabela, sa.Column(coluna, sa.String(60)))


def downgrade() -> None:
    conexao = op.get_bind()
    servicos = conexao.execute(sa.text(f"select count(*) from {SERVICOS}")).scalar_one()
    trocas = conexao.execute(sa.text(f"select count(*) from {ENCERRAMENTOS}")).scalar_one()
    if servicos or trocas:
        raise RuntimeError(
            f"downgrade recusado: {SERVICOS} tem {servicos} linha(s) e {ENCERRAMENTOS} tem {trocas}; desfazer apagaria a "
            "credencial de quem administra os consumidores e o registro das credenciais encerradas"
        )
    for tabela, coluna in reversed(ORIGENS):
        op.drop_column(tabela, coluna)
    op.drop_column(CREDENCIAIS, "primeiro_uso_em")
    op.drop_index(op.f(f"ix_{CONSUMIDORES}_servico_id"), table_name=CONSUMIDORES)
    op.drop_constraint(
        op.f(f"fk_{CONSUMIDORES}_servico_id_{SERVICOS}"), CONSUMIDORES, type_="foreignkey"
    )
    op.drop_column(CONSUMIDORES, "servico_id")
    op.drop_constraint(op.f(f"ck_{CONSUMIDORES}_suspenso_por"), CONSUMIDORES, type_="check")
    op.drop_column(CONSUMIDORES, "suspenso_por")
    op.drop_table(ENCERRAMENTOS)
    op.drop_table(CHAVES)
    op.drop_table(SERVICOS)
