"""credenciais da NFC-e (CSC/idToken) no cofre e produção habilitada por modelo

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-10

- `credenciais_nfce`: CSC selado (AES-256-GCM, AAD do tenant + UF + ambiente) e o `idToken`, um por
  `(tenant, uf, ambiente)` (ONB-073). Nunca em claro.
- `tenants.producao_modelos`: lista dos modelos com produção habilitada pelo operador (ONB-070/074). `NULL` =
  nenhum.
- `tenants.webhook_secret_anterior_selado` e `tenants.webhook_secret_rotacionado_em`: rotação do segredo de
  webhook com janela de dois segredos válidos (ONB-060).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "credenciais_nfce",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("uf", sa.String(length=2), nullable=False),
        sa.Column("ambiente", sa.String(length=1), nullable=False),
        sa.Column("id_token", sa.String(length=6), nullable=False),
        sa.Column("csc_selado", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "tenant_id", "uf", "ambiente", name="uq_credenciais_nfce_tenant_uf_ambiente"
        ),
    )
    op.add_column("tenants", sa.Column("producao_modelos", postgresql.JSONB(), nullable=True))
    op.add_column(
        "tenants", sa.Column("webhook_secret_anterior_selado", sa.LargeBinary(), nullable=True)
    )
    op.add_column(
        "tenants",
        sa.Column("webhook_secret_rotacionado_em", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tenants", "webhook_secret_rotacionado_em")
    op.drop_column("tenants", "webhook_secret_anterior_selado")
    op.drop_column("tenants", "producao_modelos")
    op.drop_table("credenciais_nfce")
