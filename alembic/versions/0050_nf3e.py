"""NF3e (modelo 66): numeração por identidade, série e ambiente; CHECK de modelo de webservices_sefaz com '66'

Revision ID: 0050
Revises: 0047
Create Date: 2026-12-13

1. `numeracao_nf3e` nasce vazia: contador por tenant, CNPJ do emitente, série e `tpAmb` (ver
   `app/db/models/nf3e.py`). A reserva é `INSERT ... ON CONFLICT DO UPDATE ... RETURNING`, como a 0016.
2. O endpoint da NF3e é por UF, ambiente e **modelo**; sem '66' no CHECK a tabela não guarda a linha e a
   emissão não tem para onde ir. O CHECK é **lido do banco** e só ganha '66' (a descida só tira '66'): outra
   migration que acrescente o próprio modelo (a da NFCom, '62', feita em paralelo) não é apagada por esta, em
   qualquer ordem de aplicação.
3. `nfe_eventos.protocolo_evento` passa de 15 para 16 posições: o protocolo da NF3e tem 16 (`TProt` do pacote,
   `[0-9]{16}`; MOC NF3e 1.00a, Visão Geral §7.6). Ampliar `VARCHAR` é só metadado no PostgreSQL.

O downgrade recusa quando há numeração de NF3e gravada (desfazer apagaria a sequência fiscal do emitente em
silêncio, e o próximo número sairia repetido) ou protocolo de evento com 16 posições (não cabe no tipo antigo);
sem esse dado, apaga as linhas de modelo 66 de `webservices_sefaz` antes de restaurar o CHECK (como a 0035).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0050"
down_revision: str | None = "0070"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


MODELO = "66"
CHECK_MODELO = "ck_webservices_sefaz_modelo"


def _modelos_no_check() -> list[str]:
    """Modelos aceitos hoje pelo CHECK de `webservices_sefaz`, na ordem em que estão.

    Busca pelo sufixo: a convenção do metadata (`ck_%(table_name)s_%(constraint_name)s`) prefixa o nome dado
    às operações, e o nome real no banco é o prefixado (o mesmo que `drop_constraint` calcula).
    """
    definicao = op.get_bind().scalar(
        sa.text(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = 'webservices_sefaz'::regclass AND conname LIKE :nome"
        ),
        {"nome": f"%{CHECK_MODELO}"},
    )
    return re.findall(r"'([0-9]{2})'", definicao)


def _recriar_check(modelos: list[str]) -> None:
    op.drop_constraint(CHECK_MODELO, "webservices_sefaz", type_="check")
    lista = ",".join(f"'{modelo}'" for modelo in modelos)
    op.create_check_constraint(CHECK_MODELO, "webservices_sefaz", f"modelo IN ({lista})")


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
        # Nome curto: a convenção do metadata (`ck_%(table_name)s_%(constraint_name)s`) completa o prefixo,
        # e o nome final é o do modelo (`ck_numeracao_nf3e_tp_amb`).
        sa.CheckConstraint("tp_amb IN ('1','2')", name="tp_amb"),
        sa.CheckConstraint("serie BETWEEN 0 AND 999", name="serie"),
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

    _recriar_check([*_modelos_no_check(), MODELO])
    op.alter_column(
        "nfe_eventos",
        "protocolo_evento",
        existing_type=sa.String(length=15),
        type_=sa.String(length=16),
        existing_nullable=True,
    )


def downgrade() -> None:
    conexao = op.get_bind()
    if conexao.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM numeracao_nf3e)")):
        raise RuntimeError(
            "downgrade da 0050 recusado: há numeração de NF3e gravada, e desfazer apagaria a sequência "
            "fiscal do emitente"
        )
    if conexao.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM nfe_eventos WHERE length(protocolo_evento) > 15)")
    ):
        raise RuntimeError(
            "downgrade da 0050 recusado: há protocolo de evento de NF3e (16 posições) que o tipo antigo "
            "não guarda"
        )
    op.alter_column(
        "nfe_eventos",
        "protocolo_evento",
        existing_type=sa.String(length=16),
        type_=sa.String(length=15),
        existing_nullable=True,
    )
    op.execute("DELETE FROM webservices_sefaz WHERE modelo = '66'")
    _recriar_check([modelo for modelo in _modelos_no_check() if modelo != MODELO])
    op.drop_index("ix_numeracao_nf3e_tenant_id", table_name="numeracao_nf3e")
    op.drop_table("numeracao_nf3e")
