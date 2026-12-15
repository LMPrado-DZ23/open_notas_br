"""documentos em contingência também do CT-e (57) e do CT-e OS (67)

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-14

Amplia o `CHECK` de `documentos_contingencia.modelo` com 57 e 67 (off-line, NT CT-e 2026.004 v1.02 §6, e SVC,
MOC CT-e 4.00 §11.3.3, do CT-e e do CT-e OS). A lista atual é **lida do catálogo** (`pg_get_constraintdef`) e só ganha os dois modelos: se outro lote
já tiver ampliado o `CHECK`, nada do que ele pôs se perde.

O downgrade **recusa** quando há linha de CT-e ou CT-e OS: apagar a linha esconderia o prazo do off-line, e manter a
linha impede recriar o `CHECK` sem os dois modelos.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELA = "documentos_contingencia"
NOME = "ck_documentos_contingencia_modelo"
MODELOS_CTE = ("57", "67")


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
    _recriar([*_modelos_atuais(), *MODELOS_CTE])


def downgrade() -> None:
    linhas = (
        op.get_bind()
        .execute(
            sa.text("select count(*) from documentos_contingencia where modelo in ('57', '67')")
        )
        .scalar_one()
    )
    if linhas:
        raise RuntimeError(
            f"{linhas} documento(s) de CT-e/CT-e OS em contingência: o CHECK sem 57 e 67 não pode ser "
            "recriado com eles na tabela; regularize ou exporte antes do downgrade"
        )
    _recriar([modelo for modelo in _modelos_atuais() if modelo not in MODELOS_CTE])
