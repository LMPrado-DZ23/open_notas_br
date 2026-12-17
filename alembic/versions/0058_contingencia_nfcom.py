"""documentos em contingência também da NFCom (62)

Revision ID: 0058
Revises: 0049
Create Date: 2026-12-15

Amplia o `CHECK` de `documentos_contingencia.modelo` com 62 (contingência off-line da NFCom, MOC NFCom 1.00a,
Visão Geral, §11). Como a 0047, a lista atual é **lida do catálogo** (`pg_get_constraintdef`) e só ganha o 62: outro
lote que amplie o mesmo `CHECK` (a NF3e, com o 66) não perde nada, em qualquer ordem.

O downgrade **recusa** quando há linha da NFCom: apagar a linha esconderia o prazo do off-line, e manter a linha
impede recriar o `CHECK` sem o 62.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0058"
down_revision: str | None = "0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELA = "documentos_contingencia"
NOME = "ck_documentos_contingencia_modelo"
MODELO = "62"


def _modelos_atuais() -> list[str]:
    definicao = (
        op.get_bind()
        .execute(
            sa.text(
                "select pg_get_constraintdef(oid) from pg_constraint "
                "where conname = :nome and conrelid = cast(:tabela as regclass)"
            ),
            {"nome": NOME, "tabela": TABELA},
        )
        .scalar_one()
    )
    return re.findall(r"'([0-9]{2})'", definicao)


def _recriar(modelos: list[str]) -> None:
    lista = ",".join(f"'{modelo}'" for modelo in sorted(set(modelos)))
    op.drop_constraint(op.f(NOME), TABELA, type_="check")
    op.create_check_constraint(op.f(NOME), TABELA, f"modelo IN ({lista})")


def upgrade() -> None:
    _recriar([*_modelos_atuais(), MODELO])


def downgrade() -> None:
    linhas = (
        op.get_bind()
        .execute(
            sa.text("select count(*) from documentos_contingencia where modelo = :modelo"),
            {"modelo": MODELO},
        )
        .scalar_one()
    )
    if linhas:
        raise RuntimeError(
            f"{linhas} NFCom em contingência: o CHECK sem 62 não pode ser recriado com elas na tabela; "
            "regularize ou exporte antes do downgrade"
        )
    _recriar([modelo for modelo in _modelos_atuais() if modelo != MODELO])
