"""Migration 0080 (referência v2 apagada continua registrada): o gatilho grava, e o downgrade só desfaz vazio.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. O que se prova:

1. o documento que já existia antes do upgrade também deixa a marca quando é apagado, inclusive pela remoção da conta;
2. com marca gravada o downgrade recusa e não desfaz nada; vazio, desfaz tabela, função e gatilho;
3. `alembic check` limpo no topo: o modelo e a migration descrevem o mesmo esquema.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import uuid

import asyncpg
import pytest

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000008001")
REF = "8" * 32


def _anterior_a_0080() -> str:
    caminho = RAIZ / "alembic" / "versions" / "0080_referencia_v2_removida.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0080", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    assert modulo.revision == "0080"
    return str(modulo.down_revision)


async def _valor(sql: str, *argumentos: object) -> object:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return await conexao.fetchval(sql, *argumentos)
    finally:
        await conexao.close()


def _objetos() -> object:
    """Tabela, função e gatilho da migration presentes no banco."""
    return _rodar(
        _valor(
            "select (select count(*) from pg_class where relname = 'referencias_v2_removidas')"
            " + (select count(*) from pg_proc where proname = 'documentos_v2_removida')"
            " + (select count(*) from pg_trigger where tgname = 'trg_documentos_v2_removida')"
        )
    )


@pytest.fixture
def anterior() -> str:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    yield _anterior_a_0080()
    _rodar(_valor("delete from tenants where id = $1", TENANT))
    if _objetos():
        _rodar(_valor("delete from referencias_v2_removidas"))
    assert _alembic("upgrade", "head").returncode == 0


def test_apagar_deixa_marca_e_o_downgrade_so_desfaz_vazio(anterior: str) -> None:
    conferencia = _alembic("check")
    assert conferencia.returncode == 0, conferencia.stdout + conferencia.stderr
    descida = _alembic("downgrade", anterior)
    assert descida.returncode == 0, descida.stderr
    assert _objetos() == 0
    _rodar(
        _valor(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            "values ($1, 'mig-0080', 'Migração 0080', 'mig0080', 'h-0080')",
            TENANT,
        )
    )
    _rodar(
        _valor(
            "insert into documentos_v2 (id, tenant_id, modelo, referencia, hash_pedido, ambiente, estado, calculo) "
            "values (gen_random_uuid(), $1, 'nfe', $2, 'h', 'producao', 'autorizado', '{}'::jsonb)",
            TENANT,
            REF,
        )
    )
    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert _objetos() == 3

    _rodar(_valor("delete from tenants where id = $1", TENANT))
    marca = "select count(*) from referencias_v2_removidas where tenant_id = $1 and referencia = $2 and modelo = 'nfe'"
    assert _rodar(_valor(marca, TENANT, REF)) == 1

    recusada = _alembic("downgrade", anterior)
    assert recusada.returncode != 0 and "downgrade recusado" in recusada.stderr
    assert _objetos() == 3 and _rodar(_valor(marca, TENANT, REF)) == 1

    _rodar(_valor("delete from referencias_v2_removidas"))
    assert _alembic("downgrade", anterior).returncode == 0
    assert _objetos() == 0
