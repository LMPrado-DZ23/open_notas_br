"""Migration 0072 (interessado CPF na distribuição DF-e): sobe, desce sem apagar dado e sobe de novo.

Banco dedicado (`notasbr_migracoes`). Prova o `CHECK` do par (tipo, documento), o `UNIQUE` com o tipo (CPF e CNPJ de
mesmos dígitos convivem) e que a descida deixa as linhas de CPF no lugar; ao subir de novo, voltam a ser CPF.
"""

from __future__ import annotations

import subprocess
import sys
import uuid

import asyncpg
import pytest

from tests.test_migration_auditoria_cadeia import _executar, _sql
from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar

ANTERIOR = "0071"
CPF = "47251420503"
CNPJ = "000" + CPF


def _tenant() -> str:
    tenant = str(uuid.uuid4())
    _rodar(
        _executar(
            "insert into tenants (id, slug, nome, status, api_key_prefix, api_key_hash) values "
            f"('{tenant}', 'ic-{tenant[:8]}', 'IC', 'ativo', 'nb_x', '{uuid.uuid4().hex * 2}')"
        )
    )
    return tenant


def _controle(tenant: str, documento: str, tipo: str | None = None) -> None:
    colunas = "id, tenant_id, documento, cnpj, ambiente" + (", tipo_interessado" if tipo else "")
    valores = f"'{uuid.uuid4()}', '{tenant}', 'nfe', '{documento}', '2'" + (
        f", '{tipo}'" if tipo else ""
    )
    _rodar(_executar(f"insert into dfe_distribuicao_controle ({colunas}) values ({valores})"))


def test_migration_0072_sobe_desce_sem_apagar_e_sobe_de_novo() -> None:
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
        tenant = _tenant()
        _controle(tenant, CNPJ, "CNPJ")
        _controle(tenant, CPF, "CPF")
        with pytest.raises(asyncpg.CheckViolationError):
            _controle(tenant, CPF + "000", "CPF")
        with pytest.raises(asyncpg.UniqueViolationError):
            _controle(tenant, CPF, "CPF")

        descida = _alembic("downgrade", ANTERIOR)
        assert descida.returncode == 0, descida.stderr
        assert _rodar(_sql("select count(*) from dfe_distribuicao_controle")) == 2, (
            "a descida apagou dado"
        )

        subida = _alembic("upgrade", "0072")
        assert subida.returncode == 0, subida.stderr
        assert (
            _rodar(
                _sql(f"select tipo_interessado from dfe_distribuicao_controle where cnpj = '{CPF}'")
            )
            == "CPF"
        )
    finally:
        _rodar(_executar("delete from tenants where slug like 'ic-%'"))
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
