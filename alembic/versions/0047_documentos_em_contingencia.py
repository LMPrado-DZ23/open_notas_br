"""documentos emitidos em contingência e o estado da regularização

Revision ID: 0047
Revises: 0042
Create Date: 2026-12-13

`documentos_contingencia` guarda, por tenant e chave, a modalidade em que o documento nasceu (`tpEmis`), o
`dhCont`/`xJust`, o prazo do manual para chegar ao autorizador normal, o protocolo do EPEC quando houver e o
desfecho das transmissões. Não é prova fiscal: o protocolo e o `proc` continuam no `fiscal_documents`.

O downgrade **recusa** quando há documento em contingência ainda não autorizado: a linha é o único lugar que
diz até quando ele tem de ser transmitido, e apagá-la esconderia um documento fora do autorizador.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0047"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "documentos_contingencia",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("fiscal_document_id", sa.Uuid(), nullable=False),
        sa.Column("modelo", sa.String(length=2), nullable=False),
        sa.Column("chave", sa.String(length=44), nullable=False),
        sa.Column("tp_emis", sa.String(length=1), nullable=False),
        sa.Column("uf", sa.String(length=2), nullable=False),
        sa.Column("ambiente", sa.String(length=1), nullable=False),
        sa.Column("autorizador", sa.String(length=10), nullable=False),
        sa.Column("dh_cont", sa.DateTime(timezone=True), nullable=True),
        sa.Column("justificativa", sa.String(length=256), nullable=True),
        sa.Column("emitido_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("prazo_transmissao", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="pendente", nullable=False),
        sa.Column("tentativas", sa.Integer(), server_default="0", nullable=False),
        sa.Column("ultimo_cstat", sa.String(length=4), nullable=True),
        sa.Column("ultimo_motivo", sa.String(length=500), nullable=True),
        sa.Column("transmitido_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("autorizado_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("epec_cstat", sa.String(length=4), nullable=True),
        sa.Column("epec_motivo", sa.String(length=500), nullable=True),
        sa.Column("epec_protocolo", sa.String(length=20), nullable=True),
        sa.Column("epec_registrado_em", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(
            "ambiente IN ('1','2')", name=op.f("ck_documentos_contingencia_ambiente")
        ),
        sa.CheckConstraint(
            "modelo IN ('55','57','58','65','67')", name=op.f("ck_documentos_contingencia_modelo")
        ),
        sa.CheckConstraint(
            "status IN ('pendente','autorizada','rejeitada','sem_confirmacao','epec_recusado')",
            name=op.f("ck_documentos_contingencia_status"),
        ),
        sa.CheckConstraint(
            "tp_emis IN ('2','4','5','6','7','8','9')",
            name=op.f("ck_documentos_contingencia_tp_emis"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "fiscal_document_id"],
            ["fiscal_documents.tenant_id", "fiscal_documents.id"],
            name="fk_documentos_contingencia_tenant_documento_fiscal",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_documentos_contingencia_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documentos_contingencia")),
        sa.UniqueConstraint("tenant_id", "chave", name="uq_documentos_contingencia_tenant_chave"),
    )
    op.create_index(
        op.f("ix_documentos_contingencia_tenant_id"),
        "documentos_contingencia",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        "ix_documentos_contingencia_tenant_status",
        "documentos_contingencia",
        ["tenant_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    pendentes = (
        op.get_bind()
        .execute(
            sa.text("select count(*) from documentos_contingencia where status <> 'autorizada'")
        )
        .scalar_one()
    )
    if pendentes:
        raise RuntimeError(
            f"{pendentes} documento(s) em contingência ainda sem autorização: o prazo de transmissão só existe "
            "nesta tabela; regularize ou exporte antes do downgrade"
        )
    op.drop_index("ix_documentos_contingencia_tenant_status", table_name="documentos_contingencia")
    op.drop_index(
        op.f("ix_documentos_contingencia_tenant_id"), table_name="documentos_contingencia"
    )
    op.drop_table("documentos_contingencia")
