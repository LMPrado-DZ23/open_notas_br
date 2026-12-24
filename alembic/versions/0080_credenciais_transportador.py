"""RNTRC, TAF e registro estadual do transportador no cofre, por CNPJ (ONB-073)

Revision ID: 0080
Revises: 0068
Create Date: 2026-12-23

Só uma tabela nova e vazia: nenhuma tabela existente muda, então o código anterior continua válido durante o deploy.
O número fica selado (AES-256-GCM, AAD do tenant + CNPJ + tipo). O downgrade apaga os cadastros, que o dono grava de
novo; os documentos já emitidos levam o número no XML.

O `down_revision` 0068 (cabeça da base deste lote) é provisório: o integrador religa a cadeia na mescla.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0080"
down_revision: str | None = "0068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "credenciais_transportador",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("cnpj", sa.String(length=14), nullable=False),
        sa.Column("tipo", sa.String(length=20), nullable=False),
        sa.Column("numero_selado", sa.LargeBinary(), nullable=False),
        sa.Column("validade", sa.Date(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "tenant_id", "cnpj", "tipo", name="uq_credenciais_transportador_tenant_cnpj_tipo"
        ),
        sa.CheckConstraint(
            "tipo in ('rntrc', 'taf', 'registro_estadual')",
            name=op.f("ck_credenciais_transportador_tipo_valido"),
        ),
    )


def downgrade() -> None:
    op.drop_table("credenciais_transportador")
