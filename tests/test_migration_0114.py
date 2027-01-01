"""Migration 0114 (slug por consumidor, pedido de autorização do frete): sobe, desce e recusa a descida com slug repetido."""

from __future__ import annotations

import subprocess
import sys
import uuid

import asyncpg
import pytest

from tests.test_migration_0088 import _sql
from tests.test_migration_roundtrip import RAIZ, _alembic

UMA, OUTRA = (uuid.UUID(f"00000000-0000-0000-0000-00000001140{n}") for n in (1, 2))
CONSUMIDOR = uuid.UUID("00000000-0000-0000-0000-000000011403")
PADRAO = uuid.UUID("00000000-0000-4000-8000-000000000001")


def _limpar() -> None:
    _sql("delete from tenants where id in ($1, $2)", UMA, OUTRA)
    _sql("delete from consumidores where id = $1", CONSUMIDOR)


@pytest.fixture(autouse=True)
def na_anterior():
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    _limpar()
    descida = _alembic("downgrade", "0114-1")
    assert descida.returncode == 0, descida.stderr
    _sql(
        "insert into consumidores (id, slug, nome) values ($1, 'mig-0114', 'Migração 0114')",
        CONSUMIDOR,
    )
    try:
        yield
    finally:
        _limpar()
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr


def _criar(tenant: uuid.UUID, consumidor: uuid.UUID) -> None:
    _sql(
        "insert into tenants (id, consumidor_id, slug, nome, api_key_prefix, api_key_hash) "
        "values ($1, $2, 'mig-0114', 'Migração 0114', 'mig-0114', $3)",
        tenant,
        consumidor,
        str(tenant),
    )


def test_o_slug_passa_a_ser_unico_por_consumidor_e_a_descida_recusa_o_repetido() -> None:
    _criar(UMA, PADRAO)
    with pytest.raises(asyncpg.UniqueViolationError):
        _criar(OUTRA, CONSUMIDOR)

    assert _alembic("upgrade", "0114").returncode == 0
    with pytest.raises(asyncpg.UniqueViolationError):
        _criar(OUTRA, PADRAO)
    _criar(OUTRA, CONSUMIDOR)
    _sql(
        "insert into frete_autorizacoes (tenant_id, estado_hash, chave_hash) values ($1, 'e', 'c')",
        OUTRA,
    )

    recusada = _alembic("downgrade", "0114-1")
    assert recusada.returncode != 0
    assert "mais de um consumidor" in recusada.stderr
    assert _sql("select count(*) from tenants where id in ($1, $2)", UMA, OUTRA) == [(2,)]

    _sql("delete from tenants where id = $1", OUTRA)
    assert _sql("select count(*) from frete_autorizacoes") == [(0,)]
    descida = _alembic("downgrade", "0114-1")
    assert descida.returncode == 0, descida.stderr
    assert _sql("select to_regclass('frete_autorizacoes') is null") == [(True,)]
    with pytest.raises(asyncpg.UniqueViolationError):
        _criar(OUTRA, CONSUMIDOR)
