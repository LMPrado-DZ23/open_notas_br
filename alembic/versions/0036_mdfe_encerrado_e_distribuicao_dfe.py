"""MDF-e encerrado (`fiscal_documents.encerrado_em`) e distribuição DF-e por documento/interessado/ambiente

Revision ID: 0036
Revises: 0035 (provisório: passa a ser 0037 quando o lote que reservou 0036 e 0037 entrar na main)
Create Date: 2026-12-10

Duas coisas do MDF-e, numa migration só (regra E4: uma por vez):

1. `fiscal_documents.encerrado_em` — o evento de encerramento (110112) já era gravado em `nfe_eventos`, mas o
   documento não tinha estado de encerrado. Mesma forma de `cancelado_em`: data, nula até o aceite. As linhas
   que já têm encerramento aceito (134/135/136, ou 631 — evento único, MOC 3.00b §6.2.1) recebem a data do
   primeiro encerramento aceito (determinístico mesmo com mais de um), com `updated_at` atualizado;
2. `dfe_distribuicao_controle` e `dfe_distribuicao_documentos` — distribuição DF-e do MDF-e (NT 2015.002) com
   escopo tenant + documento + CNPJ interessado + ambiente. As tabelas da NF-e (0020) são por tenant só e não
   comportam um segundo NSU (ver `app.db.models.distribuicao_dfe`).

Reversível: o `downgrade` remove as duas tabelas (dado recebido, não documento emitido) e a coluna; o encerramento
continua registrado em `nfe_eventos`.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0036"
#: Provisório: a cabeça da main hoje é 0035; 0036 e 0037 estão reservadas para outro lote e, quando
#: entrarem, esta linha passa a apontar para 0037.
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NSU_ZERO = "000000000000000"


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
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
    op.add_column(
        "fiscal_documents", sa.Column("encerrado_em", sa.DateTime(timezone=True), nullable=True)
    )
    # Um documento pode ter mais de uma linha de encerramento aceita (o 631 de uma repetição, por exemplo):
    # `UPDATE ... FROM` com JOIN direto escolheria uma delas ao acaso. Vale a **primeira** aceita (MIN), e a
    # linha marcada tem `updated_at = now()`, como o `onupdate` do ORM (`MixinTimestamps`) faria.
    op.execute(
        """
        UPDATE fiscal_documents AS documento
           SET encerrado_em = primeiro.encerrado_em,
               updated_at = now()
          FROM (
                SELECT evento.fiscal_document_id, MIN(evento.created_at) AS encerrado_em
                  FROM nfe_eventos AS evento
                 WHERE evento.tipo_evento = '110112'
                   AND evento.cstat IN ('134', '135', '136', '631')
                 GROUP BY evento.fiscal_document_id
               ) AS primeiro
         WHERE primeiro.fiscal_document_id = documento.id
           AND documento.tipo_documento = 'mdfe'
        """
    )

    op.create_table(
        "dfe_distribuicao_controle",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("documento", sa.String(length=8), nullable=False),
        sa.Column("cnpj", sa.String(length=14), nullable=False),
        sa.Column("ambiente", sa.String(length=1), nullable=False),
        sa.Column("ultimo_nsu", sa.String(length=15), server_default=NSU_ZERO, nullable=False),
        sa.Column("max_nsu", sa.String(length=15), server_default=NSU_ZERO, nullable=False),
        sa.Column(
            "lacunas",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("proxima_consulta_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("motivo_espera", sa.String(length=20), nullable=True),
        sa.Column("ultimo_cstat", sa.String(length=4), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "documento IN ('mdfe')", name=op.f("ck_dfe_distribuicao_controle_documento")
        ),
        sa.CheckConstraint(
            "ambiente IN ('1','2')", name=op.f("ck_dfe_distribuicao_controle_ambiente")
        ),
        sa.CheckConstraint(
            "motivo_espera IS NULL OR motivo_espera IN ('sem_documentos','consumo_indevido')",
            name=op.f("ck_dfe_distribuicao_controle_motivo_espera"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_dfe_distribuicao_controle_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dfe_distribuicao_controle")),
        sa.UniqueConstraint(
            "tenant_id",
            "documento",
            "cnpj",
            "ambiente",
            name="uq_dfe_distribuicao_controle_escopo",
        ),
    )
    op.create_table(
        "dfe_distribuicao_documentos",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("documento", sa.String(length=8), nullable=False),
        sa.Column("cnpj", sa.String(length=14), nullable=False),
        sa.Column("ambiente", sa.String(length=1), nullable=False),
        sa.Column("nsu", sa.String(length=15), nullable=False),
        sa.Column("schema", sa.String(length=60), nullable=False),
        sa.Column("chave", sa.String(length=44), nullable=True),
        sa.Column("xml", sa.Text(), nullable=False),
        *_timestamps(),
        sa.CheckConstraint(
            "documento IN ('mdfe')", name=op.f("ck_dfe_distribuicao_documentos_documento")
        ),
        sa.CheckConstraint(
            "ambiente IN ('1','2')", name=op.f("ck_dfe_distribuicao_documentos_ambiente")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_dfe_distribuicao_documentos_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dfe_distribuicao_documentos")),
        sa.UniqueConstraint(
            "tenant_id",
            "documento",
            "cnpj",
            "ambiente",
            "nsu",
            name="uq_dfe_distribuicao_documentos_escopo_nsu",
        ),
    )
    op.create_index(
        "ix_dfe_distribuicao_documentos_tenant_chave",
        "dfe_distribuicao_documentos",
        ["tenant_id", "documento", "chave"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_dfe_distribuicao_documentos_tenant_chave", table_name="dfe_distribuicao_documentos"
    )
    op.drop_table("dfe_distribuicao_documentos")
    op.drop_table("dfe_distribuicao_controle")
    op.drop_column("fiscal_documents", "encerrado_em")
