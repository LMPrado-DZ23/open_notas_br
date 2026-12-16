"""BP-e (modelo 63): numeração por identidade, série e ambiente; '63' nos CHECK de endpoints e de contingência

Revision ID: 0052
Revises: 0047
Create Date: 2026-12-15

1. `numeracao_bpe` nasce vazia: contador por tenant, CNPJ do emitente, série e `tpAmb` (ver
   `app/db/models/bpe.py`). A reserva é `INSERT ... ON CONFLICT DO UPDATE ... RETURNING`, como a 0016.
2. O endpoint do BP-e é por UF, ambiente e **modelo**: sem '63' no CHECK de `webservices_sefaz` a tabela não guarda a
   linha e a emissão não tem para onde ir.
3. O BP-e em contingência off-line (MOC BP-e 1.00b §12) tem linha em `documentos_contingencia`: '63' no CHECK de
   modelo.

Os dois CHECK são **lidos do banco** e só ganham (ou perdem) '63': outra migration que acrescente o próprio modelo
(a da NFCom e a da NF3e, feitas em paralelo) não é apagada por esta, em qualquer ordem de aplicação. O protocolo do
BP-e tem 15 dígitos (MOC §8.5), e `nfe_eventos.protocolo_evento` já tem 15: nada muda ali.

O downgrade recusa quando há numeração de BP-e gravada (desfazer apagaria a sequência fiscal do emitente em
silêncio, e o próximo número sairia repetido) ou BP-e em contingência (apagar a linha esconderia o prazo); sem esse
dado, apaga as linhas de modelo 63 de `webservices_sefaz` (catálogo, recarregável pelo importador) antes de
restaurar o CHECK.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0052"
down_revision: str | None = "0070"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MODELO = "63"
CHECKS = (
    ("webservices_sefaz", "ck_webservices_sefaz_modelo"),
    ("documentos_contingencia", "ck_documentos_contingencia_modelo"),
)


def _check(tabela: str, nome: str) -> tuple[str, list[str]]:
    """Nome real e modelos aceitos hoje pelo CHECK, na ordem em que estão.

    Busca pelo sufixo: a convenção do metadata (`ck_%(table_name)s_%(constraint_name)s`) prefixa o nome dado, e o
    nome real no banco do `webservices_sefaz` é `ck_webservices_sefaz_ck_webservices_sefaz_modelo`.
    """
    linha = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = cast(:tabela as regclass) AND conname LIKE :nome"
            ),
            {"tabela": tabela, "nome": f"%{nome}"},
        )
        .one()
    )
    return linha[0], re.findall(r"'([0-9]{2})'", linha[1])


def _recriar_check(tabela: str, nome_real: str, modelos: list[str]) -> None:
    lista = ",".join(f"'{modelo}'" for modelo in modelos)
    op.drop_constraint(op.f(nome_real), tabela, type_="check")
    op.create_check_constraint(op.f(nome_real), tabela, f"modelo IN ({lista})")


def upgrade() -> None:
    op.create_table(
        "numeracao_bpe",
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
        sa.CheckConstraint("tp_amb IN ('1','2')", name="tp_amb"),
        sa.CheckConstraint("serie BETWEEN 0 AND 999", name="serie"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_numeracao_bpe_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_numeracao_bpe"),
        sa.UniqueConstraint(
            "tenant_id", "cnpj", "serie", "tp_amb", name="uq_numeracao_bpe_identidade"
        ),
    )
    op.create_index("ix_numeracao_bpe_tenant_id", "numeracao_bpe", ["tenant_id"])
    for tabela, nome in CHECKS:
        nome_real, modelos = _check(tabela, nome)
        if MODELO not in modelos:
            _recriar_check(tabela, nome_real, [*modelos, MODELO])


def downgrade() -> None:
    conexao = op.get_bind()
    if conexao.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM numeracao_bpe)")):
        raise RuntimeError(
            "downgrade da 0052 recusado: há numeração de BP-e gravada, e desfazer apagaria a sequência "
            "fiscal do emitente"
        )
    if conexao.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM documentos_contingencia WHERE modelo = '63')")
    ):
        raise RuntimeError(
            "downgrade da 0052 recusado: há BP-e em contingência, e o CHECK sem 63 não pode ser recriado com ele"
        )
    op.execute("DELETE FROM webservices_sefaz WHERE modelo = '63'")
    for tabela, nome in CHECKS:
        nome_real, modelos = _check(tabela, nome)
        _recriar_check(tabela, nome_real, [modelo for modelo in modelos if modelo != MODELO])
    op.drop_index("ix_numeracao_bpe_tenant_id", table_name="numeracao_bpe")
    op.drop_table("numeracao_bpe")
