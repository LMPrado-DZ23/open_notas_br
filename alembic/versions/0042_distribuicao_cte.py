"""distribuição DF-e do CT-e nas tabelas por interessado

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-13

`dfe_distribuicao_controle` e `dfe_distribuicao_documentos` passam a aceitar `documento = 'cte'`: o
`CTeDistribuicaoDFe` (NT CT-e 2015.002 v1.00a) gera "um número sequencial único (NSU) para cada interessado"
(§2.4), outra sequência que a da NF-e e a do MDF-e, com o mesmo escopo tenant + CNPJ interessado + ambiente e a
mesma espera de uma hora (§2.5). Só o CHECK muda: nada é copiado nem apagado. `documentos_recebidos` já aceita
`modelo = 'cte'` desde a 0041.

O downgrade **recusa** quando há distribuição de CT-e gravada: é XML fiscal de terceiro que o interessado tem de
guardar, e o CHECK anterior não o representa. Sem dado, volta ao CHECK da 0041.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DISTRIBUICAO = ("dfe_distribuicao_controle", "dfe_distribuicao_documentos")


def _check_documento(tabela: str, valores: str) -> None:
    nome = op.f(f"ck_{tabela}_documento")
    op.drop_constraint(nome, tabela, type_="check")
    op.create_check_constraint(nome, tabela, f"documento IN ({valores})")


def upgrade() -> None:
    for tabela in DISTRIBUICAO:
        _check_documento(tabela, "'cte','mdfe','nfe'")


def downgrade() -> None:
    conexao = op.get_bind()
    distribuidos = sum(
        conexao.execute(
            sa.text(f"select count(*) from {tabela} where documento = 'cte'")
        ).scalar_one()
        for tabela in DISTRIBUICAO
    )
    if distribuidos:
        raise RuntimeError(
            f"{distribuidos} linha(s) de distribuição do CT-e gravadas: é XML fiscal de terceiro que o "
            "interessado guarda, e o esquema anterior não o representa; exporte e remova antes do downgrade"
        )
    for tabela in DISTRIBUICAO:
        _check_documento(tabela, "'mdfe','nfe'")
