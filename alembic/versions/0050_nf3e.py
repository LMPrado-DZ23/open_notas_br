"""NF3e (modelo 66): numeração por identidade, série e ambiente; CHECK de modelo de webservices_sefaz com '66'

Revision ID: 0050
Revises: 0043
Create Date: 2026-12-13

1. `numeracao_nf3e` nasce vazia: contador por tenant, CNPJ do emitente, série e `tpAmb` (ver
   `app/db/models/nf3e.py`). A reserva é `INSERT ... ON CONFLICT DO UPDATE ... RETURNING`, como a 0016.
2. O endpoint da NF3e é por UF, ambiente e **modelo**; sem '66' no CHECK a tabela não guarda a linha e a
   emissão não tem para onde ir. Mesma forma da 0035 (67).

O downgrade apaga as linhas de modelo 66 de `webservices_sefaz` antes de restaurar o CHECK (como a 0035) e
recusa quando há numeração de NF3e gravada: desfazer apagaria a sequência fiscal do emitente em silêncio, e
o próximo número sairia repetido (rejeição de duplicidade no autorizador).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0050"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "numeracao_nf3e",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("cnpj", sa.String(length=14), nullable=False),
        sa.Column("serie", sa.Integer(), nullable=False),
        sa.Column("tp_amb", sa.String(length=1), nullable=False),
        sa.Column("proximo_numero", sa.BigInteger(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("tp_amb IN ('1','2')", name="ck_numeracao_nf3e_tp_amb"),
        sa.CheckConstraint("serie BETWEEN 0 AND 999", name="ck_numeracao_nf3e_serie"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_numeracao_nf3e_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_numeracao_nf3e"),
        sa.UniqueConstraint(
            "tenant_id", "cnpj", "serie", "tp_amb", name="uq_numeracao_nf3e_identidade"
        ),
    )
    op.create_index("ix_numeracao_nf3e_tenant_id", "numeracao_nf3e", ["tenant_id"])

    op.drop_constraint("ck_webservices_sefaz_modelo", "webservices_sefaz", type_="check")
    op.create_check_constraint(
        "ck_webservices_sefaz_modelo",
        "webservices_sefaz",
        "modelo IN ('55','65','57','58','67','66')",
    )


def downgrade() -> None:
    conexao = op.get_bind()
    if conexao.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM numeracao_nf3e)")):
        raise RuntimeError(
            "downgrade da 0050 recusado: há numeração de NF3e gravada, e desfazer apagaria a sequência "
            "fiscal do emitente"
        )
    op.execute("DELETE FROM webservices_sefaz WHERE modelo = '66'")
    op.drop_constraint("ck_webservices_sefaz_modelo", "webservices_sefaz", type_="check")
    op.create_check_constraint(
        "ck_webservices_sefaz_modelo",
        "webservices_sefaz",
        "modelo IN ('55','65','57','58','67')",
    )
    op.drop_index("ix_numeracao_nf3e_tenant_id", table_name="numeracao_nf3e")
    op.drop_table("numeracao_nf3e")
