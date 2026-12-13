"""Migration 0043 (multiconsumidor, fase expand): segura com dados, reversível e recusando perder dado.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. O que se prova:

1. tenant e trilha que existiam **antes** da 0043 sobrevivem; o tenant passa a ser do consumidor padrão sem
   `UPDATE` (o `DEFAULT` constante da coluna nova) e a linha antiga da trilha fica com consumidor nulo;
2. `INSERT` de tenant sem a coluna nova (código antigo durante o deploy) continua válido;
3. o downgrade devolve o esquema anterior **com** os tenants;
4. com consumidor além do padrão, o downgrade recusa e não desfaz nada; sem ele, desfaz.
"""

from __future__ import annotations

import importlib.util
import uuid

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

PADRAO = uuid.UUID("00000000-0000-4000-8000-000000000001")
TENANT_ANTIGO = uuid.UUID("00000000-0000-0000-0000-000000004301")
TENANT_DEPLOY = uuid.UUID("00000000-0000-0000-0000-000000004302")
EVENTO_ANTIGO = uuid.UUID("00000000-0000-0000-0000-000000004303")
CONSUMIDOR_EXTRA = uuid.UUID("00000000-0000-0000-0000-000000004304")


def _anterior_a_0043() -> str:
    """`down_revision` lido do arquivo: o teste acompanha a renumeração na integração."""
    caminho = RAIZ / "alembic" / "versions" / "0043_multiconsumidor.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0043", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    assert modulo.revision == "0043"
    return str(modulo.down_revision)


async def _conectar() -> asyncpg.Connection:
    return await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))


async def _limpar_sementes() -> None:
    conexao = await _conectar()
    try:
        tem_consumidores = await conexao.fetchval(
            "select 1 from information_schema.tables where table_name = 'consumidores'"
        )
        await conexao.execute(
            "delete from tenants where id = any($1::uuid[])", [TENANT_ANTIGO, TENANT_DEPLOY]
        )
        if tem_consumidores:
            await conexao.execute("delete from consumidores where id = $1", CONSUMIDOR_EXTRA)
    finally:
        await conexao.close()


async def _semear_antes() -> None:
    conexao = await _conectar()
    try:
        await conexao.execute(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            "values ($1, 'mig-0043', 'Migração 0043', 'mig0043', 'h-0043')",
            TENANT_ANTIGO,
        )
        # A trilha recusa DELETE por trigger: o evento semeado fica, e a semente só entra uma vez.
        await conexao.execute(
            "insert into auditoria_eventos (id, tenant_id, acao, recurso_tipo, ator) "
            "values ($1, null, 'mig.0043', 'teste', 'mig') on conflict (id) do nothing",
            EVENTO_ANTIGO,
        )
    finally:
        await conexao.close()


async def _estado() -> dict[str, object]:
    conexao = await _conectar()
    try:
        coluna = bool(
            await conexao.fetchval(
                "select 1 from information_schema.columns "
                "where table_name = 'tenants' and column_name = 'consumidor_id'"
            )
        )
        tabelas = {
            linha["table_name"]
            for linha in await conexao.fetch(
                "select table_name from information_schema.tables where table_name = any($1::text[])",
                [
                    "consumidores",
                    "credenciais_consumidor",
                    "empresas",
                    "estabelecimentos",
                    "vinculos_consumidor",
                    "uso_consumidor",
                ],
            )
        }
        tenant = await conexao.fetchval("select slug from tenants where id = $1", TENANT_ANTIGO)
        estado: dict[str, object] = {"coluna": coluna, "tabelas": tabelas, "tenant": tenant}
        if coluna:
            estado["dono"] = await conexao.fetchval(
                "select consumidor_id from tenants where id = $1", TENANT_ANTIGO
            )
            estado["evento"] = await conexao.fetchval(
                "select consumidor_id from auditoria_eventos where id = $1", EVENTO_ANTIGO
            )
        return estado
    finally:
        await conexao.close()


async def _insert_sem_consumidor() -> uuid.UUID:
    conexao = await _conectar()
    try:
        await conexao.execute(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            "values ($1, 'mig-0043-deploy', 'Deploy', 'mig0043d', 'h-0043-d')",
            TENANT_DEPLOY,
        )
        return await conexao.fetchval(
            "select consumidor_id from tenants where id = $1", TENANT_DEPLOY
        )
    finally:
        await conexao.close()


async def _criar_consumidor_extra() -> None:
    conexao = await _conectar()
    try:
        await conexao.execute(
            "insert into consumidores (id, slug, nome) values ($1, 'mig-extra', 'Extra')",
            CONSUMIDOR_EXTRA,
        )
    finally:
        await conexao.close()


def test_migration_0043_preserva_tenants_e_e_reversivel() -> None:
    import subprocess
    import sys

    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    anterior = _anterior_a_0043()

    no_topo = _alembic("upgrade", "head")
    assert no_topo.returncode == 0, no_topo.stderr
    _rodar(_limpar_sementes())
    try:
        assert _alembic("downgrade", anterior).returncode == 0
        _rodar(_semear_antes())

        subida = _alembic("upgrade", "head")
        assert subida.returncode == 0, subida.stderr
        depois = _rodar(_estado())
        assert depois["coluna"] is True and len(depois["tabelas"]) == 6
        assert depois["tenant"] == "mig-0043"
        assert depois["dono"] == PADRAO, "tenant anterior à 0043 tem de ser do consumidor padrão"
        assert depois["evento"] is None, "a trilha antiga não é reescrita"
        assert _rodar(_insert_sem_consumidor()) == PADRAO

        descida = _alembic("downgrade", anterior)
        assert descida.returncode == 0, descida.stderr
        revertido = _rodar(_estado())
        assert revertido == {"coluna": False, "tabelas": set(), "tenant": "mig-0043"}

        assert _alembic("upgrade", "head").returncode == 0
        _rodar(_criar_consumidor_extra())
        recusada = _alembic("downgrade", anterior)
        assert recusada.returncode != 0
        assert "downgrade da 0043 recusado" in recusada.stderr
        assert _rodar(_estado())["coluna"] is True, "downgrade recusado não pode desfazer nada"
    finally:
        _rodar(_limpar_sementes())
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr

    # Sem o consumidor extra, a descida volta a funcionar; e o banco fica no topo para os outros testes.
    assert _alembic("downgrade", anterior).returncode == 0
    assert _alembic("upgrade", "head").returncode == 0
