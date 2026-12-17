"""NFGás (modelo 76): endpoints, numeração por identidade e documentos em contingência

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-15

Três `CHECK` de modelo ganham o 76, todos **lidos do catálogo** (`pg_get_constraintdef`) e só acrescidos dele, como
a 0047, a 0058 e a 0053: outro lote que amplie os mesmos `CHECK` (a NF3e, com o 66) não perde nada, em qualquer ordem.

1. `webservices_sefaz.modelo`: os endpoints da NFGás (`NFGasRecepcao`, `NFGasConsulta`, `NFGasRecepcaoEvento`,
   `NFGasStatusServico`), por UF, ambiente e modelo, como os da NFCom (0049);
2. `numeracao_identidade.modelo`: o contador da NFGás por tenant, CNPJ emitente, modelo, série e ambiente;
3. `documentos_contingencia.modelo`: a NFGás off-line (MOC NFGas 1.00g §11).

O downgrade **recusa** quando há número reservado ou documento em contingência da NFGás (desfazer apagaria a
sequência fiscal ou o prazo do off-line); os endpoints de modelo 76 saem antes (são catálogo, recarregável).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0054"
down_revision: str | None = "0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MODELO = "76"
#: (tabela, nome no catálogo, se o modelo é texto) dos três CHECK. O de `webservices_sefaz` tem o prefixo duplicado
#: pela convenção de nomes (a 0049 o criou com `ck_webservices_sefaz_modelo`, que a convenção prefixa).
CHECKS = (
    ("webservices_sefaz", "ck_webservices_sefaz_ck_webservices_sefaz_modelo", True),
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
        sa.text("select count(*) from numeracao_identidade where modelo = 76")
    )
    contingencia = conexao.scalar(
        sa.text("select count(*) from documentos_contingencia where modelo = '76'")
    )
    if reservas or contingencia:
        raise RuntimeError(
            "downgrade da 0054 recusado: há numeração da NFGás reservada "
            f"({reservas}) ou NFGás em contingência ({contingencia}); desfazer apagaria a sequência fiscal ou o "
            "prazo do off-line"
        )
    op.execute("DELETE FROM webservices_sefaz WHERE modelo = '76'")
    for tabela, nome, texto in CHECKS:
        _recriar(tabela, nome, texto, [m for m in _atuais(tabela, nome) if m != MODELO])
