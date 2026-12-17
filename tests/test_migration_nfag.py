"""Migration 0053 (NFAg): os três CHECK de modelo ganham o 75 lendo o atual, e voltam; o downgrade recusa com dado.

Banco dedicado, como `tests/test_migration_contingencia_cte.py`. O que se prova: a subida acrescenta o 75 ao
`webservices_sefaz`, à `numeracao_identidade` e aos `documentos_contingencia` sem perder o que outro lote pôs lá (o
66 da NF3e, aqui de mentira); a descida tira só o 75; com número reservado da NFAg, a descida recusa.
"""

from __future__ import annotations

import re
import subprocess
import sys

from tests.test_migration_contingencia_cte import TENANT, _executar, _limpar, _sql
from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar

CHECKS = {
    "webservices_sefaz": "ck_webservices_sefaz_ck_webservices_sefaz_modelo",
    "numeracao_identidade": "ck_numeracao_identidade_modelo",
    "documentos_contingencia": "ck_documentos_contingencia_modelo",
}


def _modelos(nome: str) -> set[str]:
    definicao = _rodar(
        _sql("select pg_get_constraintdef(oid) from pg_constraint where conname = $1", nome)
    )
    return set(re.findall(r"\b([0-9]{2})\b", str(definicao)))


def test_migration_0053_le_os_checks_e_e_reversivel() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    _rodar(_limpar())
    try:
        assert _alembic("downgrade", "0058").returncode == 0
        antes = {tabela: _modelos(nome) for tabela, nome in CHECKS.items()}
        assert all("75" not in modelos for modelos in antes.values())
        # Outro lote pôs o 66 no CHECK de contingência antes da 0053.
        lista = ",".join(f"'{m}'" for m in sorted(antes["documentos_contingencia"] | {"66"}))
        _rodar(
            _executar(
                "alter table documentos_contingencia drop constraint ck_documentos_contingencia_modelo; "
                "alter table documentos_contingencia add constraint ck_documentos_contingencia_modelo "
                f"check (modelo in ({lista}))"
            )
        )

        assert _alembic("upgrade", "0053").returncode == 0
        depois = {tabela: _modelos(nome) for tabela, nome in CHECKS.items()}
        assert depois["webservices_sefaz"] == antes["webservices_sefaz"] | {"75"}
        assert depois["numeracao_identidade"] == antes["numeracao_identidade"] | {"75"}
        assert depois["documentos_contingencia"] == antes["documentos_contingencia"] | {"66", "75"}

        _rodar(
            _executar(
                "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
                f"values ('{TENANT}', 'mig-0053', 'Migração 0053', 'mig0053', 'h-0053'); "
                "insert into numeracao_identidade (id, tenant_id, cnpj_emitente, modelo, serie, ambiente, "
                "proximo_numero) values (gen_random_uuid(), "
                f"'{TENANT}', '11222333000181', 75, 1, '2', 2)"
            )
        )
        recusada = _alembic("downgrade", "0058")
        assert recusada.returncode != 0 and "downgrade da 0053 recusado" in recusada.stderr
        _rodar(_limpar())
        assert _alembic("downgrade", "0058").returncode == 0
        assert _modelos(CHECKS["documentos_contingencia"]) == antes["documentos_contingencia"] | {
            "66"
        }
    finally:
        _rodar(_limpar())
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
