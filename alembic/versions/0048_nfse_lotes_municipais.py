"""lote de RPS enviado ao webservice municipal ABRASF 2.04 (recepção assíncrona)

Revision ID: 0048
Revises: 0043
Create Date: 2026-12-13

Tabela nova e vazia: guarda o protocolo de `RecepcionarLoteRps` e os itens do lote para a consulta
(`ConsultarLoteRps`) acontecer depois, em outra requisição. Não altera nada que existe. O downgrade
recusa quando há lote registrado: apagá-lo perderia o protocolo de notas que o município ainda pode
gerar.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0048"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "nfse_lotes_municipais",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("codigo_ibge", sa.String(length=7), nullable=False),
        sa.Column(
            "ambiente",
            sa.Enum(
                "homologacao",
                "producao",
                name="ambiente_lote_municipal",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("numero_lote", sa.BigInteger(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "enviando",
                "enviado",
                "processado",
                "rejeitado",
                "ambiguo",
                name="status_lote_municipal",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("protocolo", sa.String(length=50), nullable=True),
        sa.Column("situacao_municipio", sa.String(length=1), nullable=True),
        sa.Column("mensagem", sa.Text(), nullable=True),
        sa.Column("itens", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("xml_enviado", sa.Text(), nullable=True),
        sa.Column("prestador", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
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
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_nfse_lotes_municipais_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_nfse_lotes_municipais")),
        sa.UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_nfse_lotes_municipais_tenant_chave"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "codigo_ibge",
            "ambiente",
            "numero_lote",
            name="uq_nfse_lotes_municipais_numero",
        ),
    )
    op.create_index(
        op.f("ix_nfse_lotes_municipais_tenant_id"),
        "nfse_lotes_municipais",
        ["tenant_id"],
        unique=False,
    )


def downgrade() -> None:
    em_uso = op.get_bind().execute(sa.text("SELECT count(*) FROM nfse_lotes_municipais")).scalar()
    if em_uso:
        raise RuntimeError(
            f"{em_uso} lote(s) municipal(is) registrado(s): desfazer a 0048 perderia o protocolo de "
            "notas que o município ainda pode gerar. Conclua ou arquive os lotes antes."
        )
    op.drop_index(op.f("ix_nfse_lotes_municipais_tenant_id"), table_name="nfse_lotes_municipais")
    op.drop_table("nfse_lotes_municipais")
