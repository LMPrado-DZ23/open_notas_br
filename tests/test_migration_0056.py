"""Migration 0056 (exportação em lote e acesso delegado, ADR 0025): segura com dado e reversível.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. O que se prova:

1. o vínculo que existia antes sobe sem prazo e sem delegação (nada muda para ele);
2. os `CHECK` novos valem no banco: acesso delegado com escopo de escrita e `exportacao` fora da delegação são
   recusados;
3. com exportação ou vínculo delegado o downgrade recusa e não desfaz nada; sem eles, desfaz.
"""

from __future__ import annotations

import subprocess
import sys
import uuid

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

PADRAO = uuid.UUID("00000000-0000-4000-8000-000000000001")
TENANT = uuid.UUID("00000000-0000-0000-0000-000000005601")
CONSUMIDOR = uuid.UUID("00000000-0000-0000-0000-000000005602")
VINCULO = uuid.UUID("00000000-0000-0000-0000-000000005603")


async def _conectar() -> asyncpg.Connection:
    return await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))


async def _limpar() -> None:
    conexao = await _conectar()
    try:
        await conexao.execute("delete from tenants where id = $1", TENANT)
        await conexao.execute("delete from consumidores where id = $1", CONSUMIDOR)
    finally:
        await conexao.close()


async def _semear_antes() -> None:
    conexao = await _conectar()
    try:
        await conexao.execute(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            "values ($1, 'mig-0056', 'Migração 0056', 'mig0056', 'h-0056')",
            TENANT,
        )
        await conexao.execute(
            "insert into consumidores (id, slug, nome) values ($1, 'mig-0056', 'Contador')",
            CONSUMIDOR,
        )
        await conexao.execute(
            "insert into vinculos_consumidor (id, consumidor_id, tenant_id, escopos, autorizado_por) "
            "values ($1, $2, $3, '[\"leitura\"]'::jsonb, 'mig0056')",
            VINCULO,
            CONSUMIDOR,
            TENANT,
        )
    finally:
        await conexao.close()


async def _colunas() -> set[str]:
    conexao = await _conectar()
    try:
        linhas = await conexao.fetch(
            "select column_name from information_schema.columns where table_name = 'vinculos_consumidor'"
        )
        tabela = await conexao.fetchval("select to_regclass('exportacoes') is not null")
        return {linha["column_name"] for linha in linhas} | ({"<exportacoes>"} if tabela else set())
    finally:
        await conexao.close()


async def _atualizar(sql: str) -> str | None:
    """Executa `sql` no vínculo semeado; devolve o nome da constraint que recusou, ou `None`."""
    conexao = await _conectar()
    try:
        await conexao.execute(sql, VINCULO)
    except asyncpg.CheckViolationError as exc:
        return exc.constraint_name
    finally:
        await conexao.close()
    return None


async def _vinculo() -> tuple[object, object]:
    conexao = await _conectar()
    try:
        linha = await conexao.fetchrow(
            "select expira_em, delegacao from vinculos_consumidor where id = $1", VINCULO
        )
        return linha["expira_em"], linha["delegacao"]
    finally:
        await conexao.close()


def test_migration_0056_preserva_vinculo_e_e_reversivel() -> None:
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
        assert _alembic("downgrade", "0047").returncode == 0
        assert "delegacao" not in _rodar(_colunas())
        _rodar(_semear_antes())

        subida = _alembic("upgrade", "0056")
        assert subida.returncode == 0, subida.stderr
        assert {"expira_em", "delegacao", "<exportacoes>"} <= _rodar(_colunas())
        assert _rodar(_vinculo()) == (None, None), (
            "vínculo antigo continua sem prazo e sem delegação"
        )

        assert (
            _rodar(
                _atualizar(
                    "update vinculos_consumidor set escopos = '[\"exportacao\"]' where id = $1"
                )
            )
            == "ck_vinculos_consumidor_exportacao_so_delegada"
        )
        delegado = (
            'update vinculos_consumidor set escopos = \'["leitura", "exportacao"]\', '
            'delegacao = \'{"documentos": ["nfe"], "direcoes": ["emitidos"]}\' where id = $1'
        )
        assert _rodar(_atualizar(delegado)) is None
        assert (
            _rodar(
                _atualizar("update vinculos_consumidor set escopos = '[\"emissao\"]' where id = $1")
            )
            == "ck_vinculos_consumidor_delegacao_somente_leitura"
        )

        recusada = _alembic("downgrade", "0047")
        assert recusada.returncode != 0
        assert "downgrade da 0056 recusado" in recusada.stderr
        assert "vinculos_consumidor.expira_em/delegacao" in recusada.stderr
        assert "delegacao" in _rodar(_colunas()), "downgrade recusado não pode desfazer nada"

        assert (
            _rodar(
                _atualizar(
                    "update vinculos_consumidor set escopos = '[\"leitura\"]', delegacao = null where id = $1"
                )
            )
            is None
        )
        descida = _alembic("downgrade", "0047")
        assert descida.returncode == 0, descida.stderr
        assert not {"expira_em", "delegacao", "<exportacoes>"} & _rodar(_colunas())
    finally:
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
        _rodar(_limpar())
