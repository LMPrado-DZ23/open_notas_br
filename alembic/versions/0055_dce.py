"""DC-e (modelo 99): numeração por assinante, série e ambiente; protocolo de 16 dígitos; '99' na contingência

Revision ID: 0055
Revises: 0047
Create Date: 2026-12-15

1. `numeracao_dce` nasce vazia: contador por tenant, CNPJ de quem assina, série (0 a 909) e `tpAmb` (ver
   `app/db/models/dce.py`). A reserva é `INSERT ... ON CONFLICT DO UPDATE ... RETURNING`, como a 0016.
2. `nfe_eventos.protocolo_evento` vai a 16 posições: o `TProt` da DC-e tem 16 dígitos (ADR 0030, item 4.4). Só cresce
   se estiver menor (a 0049 da NFCom, feita em paralelo, faz o mesmo). Aumentar um `VARCHAR` não reescreve a tabela.
3. A DC-e em contingência off-line (Manual DC-e, Visão Geral §7) tem linha em `documentos_contingencia`: '99' no CHECK
   de modelo, **lido do banco** — outra migration que acrescente o próprio modelo (a do BP-e, feita em paralelo) não é
   apagada por esta, em qualquer ordem.

O endereço da DC-e não entra em `webservices_sefaz` (autorizador nacional único; ADR 0030, item 5): nada muda ali.

O downgrade recusa quando há dado que o esquema anterior não representa — numeração de DC-e gravada, DC-e em
contingência ou protocolo de evento de DC-e (16 posições) —: desfazer apagaria a sequência fiscal ou a prova. Sem esse
dado, o protocolo volta a 15 posições só se nenhum valor gravado passar disso (um evento de 16 posições de outro
modelo, como a NFCom, mantém a coluna como está).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0055"
down_revision: str | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MODELO = "99"
TABELA_CONTINGENCIA = "documentos_contingencia"
CHECK_CONTINGENCIA = "ck_documentos_contingencia_modelo"


def _check() -> tuple[str, list[str]]:
    """Nome real e modelos aceitos hoje pelo CHECK de `documentos_contingencia`, na ordem em que estão."""
    linha = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = cast(:tabela as regclass) AND conname LIKE :nome"
            ),
            {"tabela": TABELA_CONTINGENCIA, "nome": f"%{CHECK_CONTINGENCIA}"},
        )
        .one()
    )
    return linha[0], re.findall(r"'([0-9]{2})'", linha[1])


def _recriar_check(nome_real: str, modelos: list[str]) -> None:
    lista = ",".join(f"'{modelo}'" for modelo in modelos)
    op.drop_constraint(op.f(nome_real), TABELA_CONTINGENCIA, type_="check")
    op.create_check_constraint(op.f(nome_real), TABELA_CONTINGENCIA, f"modelo IN ({lista})")


def _tamanho_protocolo() -> int:
    return int(
        op.get_bind().scalar(
            sa.text(
                "SELECT character_maximum_length FROM information_schema.columns "
                "WHERE table_name = 'nfe_eventos' AND column_name = 'protocolo_evento'"
            )
        )
    )


def upgrade() -> None:
    op.create_table(
        "numeracao_dce",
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
        sa.CheckConstraint("tp_amb IN ('1','2')", name=op.f("ck_numeracao_dce_tp_amb")),
        sa.CheckConstraint("serie BETWEEN 0 AND 909", name=op.f("ck_numeracao_dce_serie")),
        sa.CheckConstraint("cnpj ~ '^[0-9]{14}$'", name=op.f("ck_numeracao_dce_cnpj")),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_numeracao_dce_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_numeracao_dce"),
        sa.UniqueConstraint(
            "tenant_id", "cnpj", "serie", "tp_amb", name="uq_numeracao_dce_identidade"
        ),
    )
    op.create_index("ix_numeracao_dce_tenant_id", "numeracao_dce", ["tenant_id"])
    if _tamanho_protocolo() < 16:
        op.alter_column(
            "nfe_eventos",
            "protocolo_evento",
            existing_type=sa.String(length=15),
            type_=sa.String(length=16),
            existing_nullable=True,
        )
    nome_real, modelos = _check()
    if MODELO not in modelos:
        _recriar_check(nome_real, [*modelos, MODELO])


def downgrade() -> None:
    conexao = op.get_bind()
    numeracao = conexao.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM numeracao_dce)"))
    contingencia = conexao.scalar(
        sa.text(f"SELECT EXISTS (SELECT 1 FROM {TABELA_CONTINGENCIA} WHERE modelo = '{MODELO}')")
    )
    eventos = conexao.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM nfe_eventos e JOIN fiscal_documents d "
            "ON d.id = e.fiscal_document_id WHERE d.tipo_documento = 'dce')"
        )
    )
    if numeracao or contingencia or eventos:
        raise RuntimeError(
            "downgrade da 0055 recusado: há numeração, contingência ou evento de DC-e gravado, e desfazer apagaria "
            "a sequência fiscal ou a prova"
        )
    nome_real, modelos = _check()
    _recriar_check(nome_real, [modelo for modelo in modelos if modelo != MODELO])
    longos = conexao.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM nfe_eventos WHERE length(protocolo_evento) > 15)")
    )
    if not longos:
        op.alter_column(
            "nfe_eventos",
            "protocolo_evento",
            existing_type=sa.String(length=16),
            type_=sa.String(length=15),
            existing_nullable=True,
        )
    op.drop_index("ix_numeracao_dce_tenant_id", table_name="numeracao_dce")
    op.drop_table("numeracao_dce")
