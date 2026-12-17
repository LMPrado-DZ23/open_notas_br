"""Migration 0071 (cadastro do emitente pessoa física): sobe, desce vazia, recusa descer com CPF cadastrado.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. Também prova os `CHECK` da série (920-969) e do CPF
(11 dígitos) e o `UNIQUE (tenant, série)`, direto no SQL.
"""

from __future__ import annotations

import subprocess
import sys
import uuid

import asyncpg
import pytest

from tests.test_migration_auditoria_cadeia import _executar, _sql
from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar

ANTERIOR = "0070"


def _tenant() -> str:
    tenant = str(uuid.uuid4())
    _rodar(
        _executar(
            "insert into tenants (id, slug, nome, status, api_key_prefix, api_key_hash) values "
            f"('{tenant}', 'pr-{tenant[:8]}', 'PR', 'ativo', 'nb_x', '{uuid.uuid4().hex * 2}')"
        )
    )
    return tenant


def _produtor(tenant: str, *, serie: int = 920, cpf: str = "52998224725") -> None:
    _rodar(
        _executar(
            "insert into produtores_rurais (id, tenant_id, serie, cpf, uf, ie) values "
            f"('{uuid.uuid4()}', '{tenant}', {serie}, '{cpf}', 'GO', '1234567890')"
        )
    )


def test_migration_0071_sobe_desce_e_recusa_descer_com_cpf() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    try:
        _rodar(_executar("truncate produtores_rurais"))
        assert _alembic("downgrade", ANTERIOR).returncode == 0
        assert _rodar(_sql("select to_regclass('produtores_rurais')")) is None
        assert _alembic("upgrade", "0071").returncode == 0

        tenant = _tenant()
        _produtor(tenant)
        for serie, cpf, erro in (
            (919, "52998224725", asyncpg.CheckViolationError),
            (970, "52998224725", asyncpg.CheckViolationError),
            (921, "5299822472X", asyncpg.CheckViolationError),
            (920, "11144477735", asyncpg.UniqueViolationError),
        ):
            with pytest.raises(erro):
                _produtor(tenant, serie=serie, cpf=cpf)
        # O mesmo CPF e a mesma série em outro tenant: cadastro próprio.
        _produtor(_tenant())

        recusada = _alembic("downgrade", ANTERIOR)
        assert recusada.returncode != 0
        assert "emitente(s) pessoa física cadastrado(s)" in recusada.stderr
        assert "52998224725" not in recusada.stderr
        assert _rodar(_sql("select count(*) from produtores_rurais")) == 2
    finally:
        _rodar(
            _executar("truncate produtores_rurais", "delete from tenants where slug like 'pr-%'")
        )
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
