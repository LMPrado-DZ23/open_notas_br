"""Migration 0046 (venda → documento e responsável técnico): segura com dados, reversível e sem perder dado.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. O que se prova:

1. o upgrade só cria tabelas: um tenant que existia antes continua igual;
2. o downgrade vazio volta ao esquema anterior, com o tenant;
3. com dado em qualquer tabela nova, o downgrade recusa e não desfaz nada; sem o dado, desfaz.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import uuid

import asyncpg
import pytest

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000004601")
TABELAS = ("regras_documento", "vendas", "responsaveis_tecnicos", "csrt_tenant")
SEMENTES = {
    "regras_documento": "insert into regras_documento (id, tenant_id, versao, regras) "
    "values (gen_random_uuid(), $1, 1, '[]'::jsonb)",
    "vendas": "insert into vendas (id, tenant_id, referencia, hash_pedido, estado, corpo) "
    "values (gen_random_uuid(), $1, 'r', 'h', 'aguardando_gatilho', '{}'::jsonb)",
    "responsaveis_tecnicos": "insert into responsaveis_tecnicos (id, tenant_id, cnpj, contato, email, fone) "
    "values (gen_random_uuid(), $1, '11222333000181', 'c', 'e@x.invalid', '6299999')",
    "csrt_tenant": "insert into csrt_tenant (id, tenant_id, uf, id_csrt, csrt_selado) "
    "values (gen_random_uuid(), $1, 'PR', '01', '\\x00'::bytea)",
}


def _anterior_a_0046() -> str:
    """`down_revision` lido do arquivo: o teste acompanha a renumeração na integração."""
    caminho = RAIZ / "alembic" / "versions" / "0046_vendas_responsavel_tecnico.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0046", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    assert modulo.revision == "0046"
    return str(modulo.down_revision)


async def _executar(*comandos: tuple[str, tuple]) -> None:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        for sql, argumentos in comandos:
            await conexao.execute(sql, *argumentos)
    finally:
        await conexao.close()


async def _estado() -> tuple[set[str], str | None]:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        tabelas = {
            linha["table_name"]
            for linha in await conexao.fetch(
                "select table_name from information_schema.tables where table_name = any($1::text[])",
                list(TABELAS),
            )
        }
        return tabelas, await conexao.fetchval("select slug from tenants where id = $1", TENANT)
    finally:
        await conexao.close()


def _limpar() -> None:
    _rodar(_executar(("delete from tenants where id = $1", (TENANT,))))


@pytest.fixture(scope="module")
def anterior() -> str:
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
    yield _anterior_a_0046()
    _limpar()
    assert _alembic("upgrade", "head").returncode == 0


def test_upgrade_preserva_dados_e_downgrade_vazio_desfaz(anterior: str) -> None:
    assert _alembic("downgrade", anterior).returncode == 0
    _rodar(
        _executar(
            (
                "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
                "values ($1, 'mig-0046', 'Migração 0046', 'mig0046', 'h-0046')",
                (TENANT,),
            )
        )
    )
    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert _rodar(_estado()) == (set(TABELAS), "mig-0046")

    descida = _alembic("downgrade", anterior)
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_estado()) == (set(), "mig-0046")
    assert _alembic("upgrade", "head").returncode == 0


@pytest.mark.parametrize("tabela", TABELAS)
def test_downgrade_recusa_com_dado_em_qualquer_tabela_nova(anterior: str, tabela: str) -> None:
    _rodar(
        _executar(
            (
                "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
                "values ($1, 'mig-0046', 'Migração 0046', 'mig0046', 'h-0046') on conflict do nothing",
                (TENANT,),
            ),
            (SEMENTES[tabela], (TENANT,)),
        )
    )
    try:
        recusada = _alembic("downgrade", anterior)
        assert recusada.returncode != 0
        assert "downgrade da 0046 recusado" in recusada.stderr and tabela in recusada.stderr
        assert _rodar(_estado())[0] == set(TABELAS), "downgrade recusado não pode desfazer nada"
    finally:
        _limpar()
    assert _alembic("downgrade", anterior).returncode == 0, (
        "sem o dado, a descida volta a funcionar"
    )
    assert _alembic("upgrade", "head").returncode == 0
