"""multiconsumidor: consumidor acima do tenant, credenciais, empresas, estabelecimentos, vínculos e uso

Revision ID: 0043
Revises: 0041
Create Date: 2026-12-13

Fase **expand** do expand-contract do multiconsumidor (ADR 0015). Nada que existe muda de significado:

1. `consumidores` nasce com **um** registro, o consumidor padrão (`00000000-0000-4000-8000-000000000001`, slug
   `padrao`);
2. `tenants.consumidor_id` entra `NOT NULL` com esse id como `DEFAULT`. No PostgreSQL 11+ uma coluna nova com
   default constante é só metadado — a tabela não é reescrita e todo tenant existente passa a pertencer ao
   consumidor padrão sem `UPDATE`. A FK entra `NOT VALID` e é validada depois, com trava que não bloqueia
   escrita. Código antigo que insere tenant sem a coluna continua válido durante o deploy;
3. `auditoria_eventos.consumidor_id` entra nulo (linhas antigas não têm consumidor; a trilha é imutável e não é
   reescrita);
4. tabelas novas e vazias: `credenciais_consumidor`, `empresas`, `estabelecimentos`, `vinculos_consumidor`,
   `uso_consumidor`.

A fase **contract** (migration futura, fora deste lote): remover o `DEFAULT` de `tenants.consumidor_id` quando
nenhum caminho de escrita depender dele — hoje o próprio `POST /v1/tenants` já grava o consumidor padrão de
forma explícita, então o default só cobre código antigo durante o deploy e carga manual.

O downgrade **recusa** quando há dado que o esquema anterior não representa — consumidor além do padrão, tenant
de outro consumidor, credencial, empresa, estabelecimento, vínculo ou uso registrado —, como a 0041 faz com
documento recebido: desfazer apagaria credenciais e autorizações em silêncio. Sem esse dado, desfaz tudo.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0043"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONSUMIDOR_PADRAO_ID = "00000000-0000-4000-8000-000000000001"
DEFAULT_TENANT = sa.text(f"'{CONSUMIDOR_PADRAO_ID}'::uuid")
TABELAS_NOVAS = (
    "uso_consumidor",
    "vinculos_consumidor",
    "estabelecimentos",
    "empresas",
    "credenciais_consumidor",
)


def _timestamps() -> list[sa.Column]:
    return [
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


def upgrade() -> None:
    op.create_table(
        "consumidores",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("nome", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="ativo", nullable=False),
        *_timestamps(),
        sa.CheckConstraint("status IN ('ativo', 'suspenso')", name=op.f("ck_consumidores_status")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_consumidores")),
        sa.UniqueConstraint("slug", name=op.f("uq_consumidores_slug")),
    )
    op.execute(
        sa.text(
            "INSERT INTO consumidores (id, slug, nome) VALUES "
            f"('{CONSUMIDOR_PADRAO_ID}'::uuid, 'padrao', 'Consumidor padrão (tenants anteriores à 0043)')"
        )
    )

    op.add_column(
        "tenants",
        sa.Column("consumidor_id", sa.Uuid(), server_default=DEFAULT_TENANT, nullable=False),
    )
    # NOT VALID + VALIDATE: a validação usa SHARE UPDATE EXCLUSIVE, que não bloqueia INSERT/UPDATE em tenants.
    op.execute(
        "ALTER TABLE tenants ADD CONSTRAINT fk_tenants_consumidor_id_consumidores "
        "FOREIGN KEY (consumidor_id) REFERENCES consumidores (id) ON DELETE RESTRICT NOT VALID"
    )
    op.execute("ALTER TABLE tenants VALIDATE CONSTRAINT fk_tenants_consumidor_id_consumidores")
    op.create_index(op.f("ix_tenants_consumidor_id"), "tenants", ["consumidor_id"])

    op.add_column("auditoria_eventos", sa.Column("consumidor_id", sa.Uuid(), nullable=True))
    op.create_index(
        "ix_auditoria_eventos_consumidor", "auditoria_eventos", ["consumidor_id", "criado_em"]
    )

    op.create_table(
        "credenciais_consumidor",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("consumidor_id", sa.Uuid(), nullable=False),
        sa.Column("nome", sa.String(length=120), nullable=False),
        sa.Column("prefixo", sa.String(length=16), nullable=False),
        sa.Column("chave_hash", sa.String(length=64), nullable=False),
        sa.Column("escopos", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("expira_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revogada_em", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["consumidor_id"],
            ["consumidores.id"],
            name=op.f("fk_credenciais_consumidor_consumidor_id_consumidores"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_credenciais_consumidor")),
        sa.UniqueConstraint("chave_hash", name=op.f("uq_credenciais_consumidor_chave_hash")),
    )
    op.create_index(
        "ix_credenciais_consumidor_consumidor", "credenciais_consumidor", ["consumidor_id"]
    )

    op.create_table(
        "empresas",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("cnpj_raiz", sa.String(length=8), nullable=False),
        sa.Column("nome", sa.String(length=200), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_empresas_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_empresas")),
        sa.UniqueConstraint("id", "tenant_id", name="uq_empresas_id_tenant"),
        sa.UniqueConstraint("tenant_id", "cnpj_raiz", name="uq_empresas_tenant_cnpj_raiz"),
    )

    op.create_table(
        "estabelecimentos",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("empresa_id", sa.Uuid(), nullable=False),
        sa.Column("cnpj", sa.String(length=14), nullable=False),
        sa.Column("nome", sa.String(length=200), nullable=True),
        sa.Column("uf", sa.String(length=2), nullable=True),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["empresa_id", "tenant_id"],
            ["empresas.id", "empresas.tenant_id"],
            name="fk_estabelecimentos_empresa_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_estabelecimentos_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_estabelecimentos")),
        sa.UniqueConstraint("tenant_id", "cnpj", name="uq_estabelecimentos_tenant_cnpj"),
    )
    op.create_index("ix_estabelecimentos_empresa", "estabelecimentos", ["empresa_id"])

    op.create_table(
        "vinculos_consumidor",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("consumidor_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("escopos", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("autorizado_por", sa.String(length=16), nullable=False),
        sa.Column("revogado_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("chave_prefixo", sa.String(length=16), nullable=True),
        sa.Column("chave_hash", sa.String(length=64), nullable=True),
        sa.Column("chave_emitida_em", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["consumidor_id"],
            ["consumidores.id"],
            name=op.f("fk_vinculos_consumidor_consumidor_id_consumidores"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_vinculos_consumidor_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vinculos_consumidor")),
        sa.UniqueConstraint("chave_hash", name=op.f("uq_vinculos_consumidor_chave_hash")),
    )
    op.create_index(
        "uq_vinculos_consumidor_ativo",
        "vinculos_consumidor",
        ["consumidor_id", "tenant_id"],
        unique=True,
        postgresql_where=sa.text("revogado_em IS NULL"),
    )
    op.create_index("ix_vinculos_consumidor_tenant", "vinculos_consumidor", ["tenant_id"])

    op.create_table(
        "uso_consumidor",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("consumidor_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("dia", sa.Date(), nullable=False),
        sa.Column("operacao", sa.String(length=8), nullable=False),
        sa.Column("total", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "atualizado_em",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "operacao IN ('leitura', 'escrita')", name=op.f("ck_uso_consumidor_operacao")
        ),
        sa.ForeignKeyConstraint(
            ["consumidor_id"],
            ["consumidores.id"],
            name=op.f("fk_uso_consumidor_consumidor_id_consumidores"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_uso_consumidor_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_uso_consumidor")),
        sa.UniqueConstraint(
            "consumidor_id",
            "tenant_id",
            "dia",
            "operacao",
            name="uq_uso_consumidor_chave",
            postgresql_nulls_not_distinct=True,
        ),
    )


def downgrade() -> None:
    conexao = op.get_bind()
    outros_consumidores = conexao.execute(
        sa.text("select count(*) from consumidores where id <> :padrao"),
        {"padrao": CONSUMIDOR_PADRAO_ID},
    ).scalar_one()
    com_dado = [
        tabela
        for tabela in TABELAS_NOVAS
        if conexao.execute(sa.text(f"select count(*) from {tabela}")).scalar_one()
    ]
    if outros_consumidores or com_dado:
        raise RuntimeError(
            "downgrade da 0043 recusado: há consumidor além do padrão ou dado em "
            + (", ".join(com_dado) or "consumidores")
            + "; o esquema anterior não representa consumidor nem vínculo, e desfazer apagaria "
            "credenciais e autorizações sem rastro"
        )

    op.drop_table("uso_consumidor")
    op.drop_index("ix_vinculos_consumidor_tenant", table_name="vinculos_consumidor")
    op.drop_index("uq_vinculos_consumidor_ativo", table_name="vinculos_consumidor")
    op.drop_table("vinculos_consumidor")
    op.drop_index("ix_estabelecimentos_empresa", table_name="estabelecimentos")
    op.drop_table("estabelecimentos")
    op.drop_table("empresas")
    op.drop_index("ix_credenciais_consumidor_consumidor", table_name="credenciais_consumidor")
    op.drop_table("credenciais_consumidor")
    op.drop_index("ix_auditoria_eventos_consumidor", table_name="auditoria_eventos")
    op.drop_column("auditoria_eventos", "consumidor_id")
    op.drop_index(op.f("ix_tenants_consumidor_id"), table_name="tenants")
    op.drop_constraint("fk_tenants_consumidor_id_consumidores", "tenants", type_="foreignkey")
    op.drop_column("tenants", "consumidor_id")
    op.drop_table("consumidores")
