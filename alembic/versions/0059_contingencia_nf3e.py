"""documentos em contingência também da NF3e (66)

Revision ID: 0059
Revises: 0050
Create Date: 2026-12-15

Amplia o `CHECK` de `documentos_contingencia.modelo` com o 66 (contingência off-line da NF3e, MOC NF3e 1.00a Visão
Geral §11). A lista atual é **lida do catálogo** (`pg_get_constraintdef`) e só ganha o 66, como a 0047: o lote da
NFCom acrescenta o próprio modelo em paralelo, e nada do que ele pôs se perde em qualquer ordem de aplicação.

O downgrade **recusa** quando há linha de NF3e: apagar a linha esconderia o prazo do off-line, e manter a linha
impede recriar o `CHECK` sem o 66.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0059"
down_revision: str | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELA = "documentos_contingencia"
NOME = "ck_documentos_contingencia_modelo"
MODELO = "66"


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
        .execute(sa.text("select count(*) from documentos_contingencia where modelo = '66'"))
        .scalar_one()
    )
    if linhas:
        raise RuntimeError(
            f"{linhas} NF3e em contingência: o CHECK sem 66 não pode ser recriado com elas na tabela; "
            "regularize ou exporte antes do downgrade"
        )
    _recriar([modelo for modelo in _modelos_atuais() if modelo != MODELO])
