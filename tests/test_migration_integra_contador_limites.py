"""Migration 0068 (Integra Contador: limites, uso, procurador e autor da operação): segura e reversível.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. O que se prova:

1. o upgrade só cria tabelas e uma coluna nula: a operação que existia antes continua igual, com `autor` nulo;
2. o downgrade vazio volta ao esquema anterior sem perder a operação;
3. com uso contado, ou com operação feita por procurador, o downgrade recusa e não desfaz nada; sem eles, desfaz.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import uuid

import asyncpg
import pytest

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000006801")
TABELAS = ("integra_contador_limites", "integra_contador_uso", "integra_contador_procuradores")
OPERACAO = (
    "insert into integra_contador_operacoes (id, tenant_id, chave_idempotencia, hash_pedido, ambiente, "
    "id_servico, contribuinte, situacao, pedido, antes) values (gen_random_uuid(), $1, 'k-0068', 'h', "
    "'simulacao', 'TRANSDECLARACAO141', '11444777000161', 'concluida', '{}'::jsonb, '{}'::jsonb)"
)
#: O que trava o downgrade: uso contado e operação com autor.
BLOQUEIOS = {
    "uso": (
        "insert into integra_contador_uso (id, tenant_id, inicio, requisicoes, custo_centavos) "
        "values (gen_random_uuid(), $1, '2027-01-01', 1, 24)",
        "integra_contador_uso",
    ),
    "autor": (
        "update integra_contador_operacoes set autor = '52998224725' where tenant_id = $1",
        "procurador",
    ),
}


def _anterior_a_0068() -> str:
    caminho = RAIZ / "alembic" / "versions" / "0068_integra_contador_limites.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0068", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    assert modulo.revision == "0068"
    return str(modulo.down_revision)


async def _executar(*comandos: tuple[str, tuple]) -> None:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        for sql, argumentos in comandos:
            await conexao.execute(sql, *argumentos)
    finally:
        await conexao.close()


async def _estado() -> tuple[set[str], bool, int]:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        tabelas = {
            linha["table_name"]
            for linha in await conexao.fetch(
                "select table_name from information_schema.tables where table_name = any($1::text[])",
                list(TABELAS),
            )
        }
        coluna = bool(
            await conexao.fetchval(
                "select count(*) from information_schema.columns "
                "where table_name = 'integra_contador_operacoes' and column_name = 'autor'"
            )
        )
        operacoes = await conexao.fetchval(
            "select count(*) from integra_contador_operacoes where tenant_id = $1", TENANT
        )
        return tabelas, coluna, operacoes
    finally:
        await conexao.close()


def _limpar() -> None:
    _rodar(
        _executar(
            ("delete from integra_contador_operacoes where tenant_id = $1", (TENANT,)),
            ("delete from tenants where id = $1", (TENANT,)),
        )
    )


def _semear() -> None:
    _rodar(
        _executar(
            (
                "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
                "values ($1, 'mig-0068', 'Migração 0068', 'mig0068', 'h-0068') on conflict do nothing",
                (TENANT,),
            ),
            (OPERACAO, (TENANT,)),
        )
    )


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
    yield _anterior_a_0068()
    _limpar()
    assert _alembic("upgrade", "head").returncode == 0


def test_upgrade_preserva_a_operacao_e_downgrade_vazio_desfaz(anterior: str) -> None:
    assert _alembic("downgrade", anterior).returncode == 0
    _semear()
    try:
        subida = _alembic("upgrade", "head")
        assert subida.returncode == 0, subida.stderr
        assert _rodar(_estado()) == (set(TABELAS), True, 1)
        descida = _alembic("downgrade", anterior)
        assert descida.returncode == 0, descida.stderr
        assert _rodar(_estado()) == (set(), False, 1)
    finally:
        _limpar()
    assert _alembic("upgrade", "head").returncode == 0


@pytest.mark.parametrize("bloqueio", sorted(BLOQUEIOS))
def test_downgrade_recusa_com_uso_ou_operacao_de_procurador(anterior: str, bloqueio: str) -> None:
    sql, trecho = BLOQUEIOS[bloqueio]
    _semear()
    _rodar(_executar((sql, (TENANT,))))
    try:
        recusada = _alembic("downgrade", anterior)
        assert recusada.returncode != 0
        assert "downgrade da 0068 recusado" in recusada.stderr and trecho in recusada.stderr
        assert _rodar(_estado()) == (set(TABELAS), True, 1), "downgrade recusado não desfaz nada"
    finally:
        _rodar(_executar(("delete from integra_contador_uso where tenant_id = $1", (TENANT,))))
        _limpar()
    assert _alembic("downgrade", anterior).returncode == 0, "sem o bloqueio, a descida funciona"
    assert _alembic("upgrade", "head").returncode == 0
