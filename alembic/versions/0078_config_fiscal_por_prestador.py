"""Configuração fiscal da NFS-e por prestador: duas filiais no mesmo município (ONB-071)

Revision ID: 0078
Revises: 0077
Create Date: 2026-12-19

A chave de `tenant_fiscal_configs` era (tenant, município, ambiente): a segunda filial no município tomava o lugar da
primeira. Passa a ser (tenant, CNPJ do prestador, município, ambiente). Nenhuma linha muda, e o número da DPS
continua na linha de cada prestador. Sem CNPJ, o prestador é o titular do certificado: uma só por município e ambiente
(`NULLS NOT DISTINCT`).

A descida recusa quando já há mais de um prestador no mesmo município e ambiente: a chave anterior não os representa, e
escolher um apagaria a configuração e a sequência de DPS do outro.

O número 0078 e o `down_revision` 0077 são provisórios: o integrador religa a cadeia na mescla.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0078"
down_revision: str | None = "0077"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELA = "tenant_fiscal_configs"
NOVA = "uq_tenant_fiscal_configs_prestador_municipio_ambiente"
ANTERIOR = "uq_tenant_fiscal_configs_tenant_municipio_ambiente"


def upgrade() -> None:
    op.create_unique_constraint(
        op.f(NOVA),
        TABELA,
        ["tenant_id", "cnpj_prestador", "municipio_ibge", "ambiente"],
        postgresql_nulls_not_distinct=True,
    )
    op.drop_constraint(op.f(ANTERIOR), TABELA, type_="unique")


def downgrade() -> None:
    repetidos = op.get_bind().scalar(
        sa.text(
            f"SELECT count(*) FROM (SELECT 1 FROM {TABELA} "
            "GROUP BY tenant_id, municipio_ibge, ambiente HAVING count(*) > 1) r"
        )
    )
    if repetidos:
        raise RuntimeError(
            f"downgrade da 0078 recusado: há mais de um prestador no mesmo município e ambiente ({repetidos}); a chave "
            "anterior não os representa"
        )
    op.create_unique_constraint(op.f(ANTERIOR), TABELA, ["tenant_id", "municipio_ibge", "ambiente"])
    op.drop_constraint(op.f(NOVA), TABELA, type_="unique")
