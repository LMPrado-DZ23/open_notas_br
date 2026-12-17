"""DC-e (modelo 99): numeração por identidade e documentos em contingência

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-15

Dois `CHECK` de modelo ganham o 99, **lidos do catálogo** (`pg_get_constraintdef`) e só acrescidos dele, como a 0054:
outro lote que amplie os mesmos `CHECK` (o BP-e, feito em paralelo) não perde nada, em qualquer ordem.

1. `numeracao_identidade.modelo`: o contador da DC-e por tenant, CNPJ, modelo, série e ambiente. O CNPJ é o de **quem
   assina** (marketplace, transportadora ou usuário emitente), que é o da chave (NT 2024.001 §3.1);
2. `documentos_contingencia.modelo`: a DC-e off-line (Manual DC-e, Visão Geral §7).

O endereço da DC-e não entra em `webservices_sefaz` (autorizador nacional único; ADR 0030, item 5). O protocolo de
evento de 16 posições (`TProt`) já cabe desde a 0050.

O downgrade **recusa** quando há número reservado ou DC-e em contingência: desfazer apagaria a sequência fiscal ou o
prazo do off-line.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0055"
down_revision: str | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MODELO = "99"
#: (tabela, nome no catálogo, se o modelo é texto) dos dois CHECK.
CHECKS = (
    ("numeracao_identidade", "ck_numeracao_identidade_modelo", False),
    ("documentos_contingencia", "ck_documentos_contingencia_modelo", True),
)


def _atuais(tabela: str, nome: str) -> list[str]:
    definicao = (
        op.get_bind()
        .execute(
            sa.text(
                "select pg_get_constraintdef(oid) from pg_constraint "
                "where conname = :nome and conrelid = cast(:tabela as regclass)"
            ),
            {"nome": nome, "tabela": tabela},
        )
        .scalar_one()
    )
    return re.findall(r"\b([0-9]{2})\b", definicao)


def _recriar(tabela: str, nome: str, texto: bool, modelos: list[str]) -> None:
    ordenados = sorted(set(modelos), key=int)
    lista = ",".join(f"'{m}'" if texto else m for m in ordenados)
    op.drop_constraint(op.f(nome), tabela, type_="check")
    op.create_check_constraint(op.f(nome), tabela, f"modelo IN ({lista})")


def upgrade() -> None:
    for tabela, nome, texto in CHECKS:
        _recriar(tabela, nome, texto, [*_atuais(tabela, nome), MODELO])


def downgrade() -> None:
    conexao = op.get_bind()
    reservas = conexao.scalar(
        sa.text("select count(*) from numeracao_identidade where modelo = 99")
    )
    contingencia = conexao.scalar(
        sa.text("select count(*) from documentos_contingencia where modelo = '99'")
    )
    if reservas or contingencia:
        raise RuntimeError(
            "downgrade da 0055 recusado: há numeração da DC-e reservada "
            f"({reservas}) ou DC-e em contingência ({contingencia}); desfazer apagaria a sequência fiscal ou o "
            "prazo do off-line"
        )
    for tabela, nome, texto in CHECKS:
        _recriar(tabela, nome, texto, [m for m in _atuais(tabela, nome) if m != MODELO])
