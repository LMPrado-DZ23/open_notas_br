"""interessado CPF na distribuição DF-e e nos documentos recebidos

Revision ID: 0072
Revises: 0071
Create Date: 2026-12-15

`dfe_distribuicao_controle`, `dfe_distribuicao_documentos` e `documentos_recebidos` ganham `tipo_interessado`
(`CNPJ` ou `CPF`, NT 2014.002 v1.40, 3.4.2: o interessado do `distDFeInt` é CNPJ ou CPF). As linhas existentes são
de CNPJ (o motor só consultava CNPJ): o `server_default` as marca assim, e a linha de 11 dígitos que tenha sobrado
de um downgrade volta a ser CPF. O tipo entra nos
`UNIQUE` de escopo, e um `CHECK` amarra o tipo ao tamanho do documento (CPF 11 dígitos, CNPJ 14 posições): o NSU, a
espera e a trava ficam por (tipo, documento), e o CPF nunca se confunde com um CNPJ de mesmos dígitos.

O downgrade **não apaga dado**: volta os `UNIQUE` antigos e tira a coluna. As linhas de CPF continuam (11 dígitos na
coluna `cnpj`, distintas de qualquer CNPJ); se houver CPF e CNPJ que colidam no `UNIQUE` antigo, a recriação falha e
a descida é desfeita, sem perder nada.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0072"
down_revision: str | None = "0071"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECK = (
    "(tipo_interessado = 'CPF' AND cnpj ~ '^[0-9]{11}$') OR "
    "(tipo_interessado = 'CNPJ' AND char_length(cnpj) = 14)"
)
#: tabela -> (nome do UNIQUE, colunas antes, colunas depois)
ESCOPOS = {
    "dfe_distribuicao_controle": (
        "uq_dfe_distribuicao_controle_escopo",
        ["tenant_id", "documento", "cnpj", "ambiente"],
        ["tenant_id", "documento", "tipo_interessado", "cnpj", "ambiente"],
    ),
    "dfe_distribuicao_documentos": (
        "uq_dfe_distribuicao_documentos_escopo_nsu",
        ["tenant_id", "documento", "cnpj", "ambiente", "nsu"],
        ["tenant_id", "documento", "tipo_interessado", "cnpj", "ambiente", "nsu"],
    ),
    "documentos_recebidos": (
        "uq_documentos_recebidos_escopo_chave",
        ["tenant_id", "modelo", "cnpj", "ambiente", "chave"],
        ["tenant_id", "modelo", "tipo_interessado", "cnpj", "ambiente", "chave"],
    ),
}


def upgrade() -> None:
    for tabela, (unico, _, depois) in ESCOPOS.items():
        op.add_column(
            tabela,
            sa.Column(
                "tipo_interessado", sa.String(length=4), server_default="CNPJ", nullable=False
            ),
        )
        # Linha de CPF que sobreviveu a um downgrade (11 dígitos na coluna `cnpj`) volta a ser CPF.
        op.execute(f"UPDATE {tabela} SET tipo_interessado = 'CPF' WHERE cnpj ~ '^[0-9]{{11}}$'")
        op.create_check_constraint(op.f(f"ck_{tabela}_interessado"), tabela, CHECK)
        op.drop_constraint(unico, tabela, type_="unique")
        op.create_unique_constraint(unico, tabela, depois)


def downgrade() -> None:
    for tabela, (unico, antes, _) in ESCOPOS.items():
        op.drop_constraint(unico, tabela, type_="unique")
        op.create_unique_constraint(unico, tabela, antes)
        op.drop_constraint(op.f(f"ck_{tabela}_interessado"), tabela, type_="check")
        op.drop_column(tabela, "tipo_interessado")
