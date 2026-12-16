"""Migration 0070 (eventos do tomador): sobe a tabela, o `alembic check` fica limpo, a descida recusa com dado.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral: com linha em `eventos_recebido` a descida recusa e não
desfaz nada; vazia, desfaz, e a subida volta a criar a tabela.
"""

from __future__ import annotations

import subprocess
import sys
import uuid

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000007001")
DOCUMENTO = uuid.UUID("00000000-0000-0000-0000-000000007002")
EVENTO = uuid.UUID("00000000-0000-0000-0000-000000007003")
CHAVE = "52261211222333000181570010000000012000000013"


async def _conexao() -> asyncpg.Connection:
    return await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))


async def _tabela_existe() -> bool:
    conexao = await _conexao()
    try:
        return bool(await conexao.fetchval("select to_regclass('eventos_recebido') is not null"))
    finally:
        await conexao.close()


#: A revisão logo antes da 0070 na cadeia (0047, 0048, 0056, 0075, 0064, 0070).
ANTERIOR = "0064"
TABELAS_DA_RESERVA = ("nfe_eventos", "eventos_recebido")


async def _colunas_de_reserva() -> set[str]:
    """Das duas tabelas que a 0070 toca, no schema atual, quais têm `reservado_ate` (a reserva da tentativa em voo,
    `app.core.retorno_de_evento`). Outra tabela que um dia use a coluna não interessa a este teste."""
    conexao = await _conexao()
    try:
        linhas = await conexao.fetch(
            "select table_name from information_schema.columns "
            "where column_name = 'reservado_ate' and table_schema = current_schema() "
            "and table_name = any($1::text[])",
            list(TABELAS_DA_RESERVA),
        )
    finally:
        await conexao.close()
    return {linha["table_name"] for linha in linhas}


async def _semear() -> None:
    conexao = await _conexao()
    try:
        await conexao.execute(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            "values ($1, 'mig-0070', 'Migração 0070', 'mig0070', 'h-0070')",
            TENANT,
        )
        await conexao.execute(
            "insert into documentos_recebidos (id, tenant_id, modelo, direcao, cnpj, ambiente, chave, nsu, "
            "tipo, situacao, xml_completo) "
            "values ($1, $2, 'cte', 'recebido', '11222333000181', '2', $3, '1', 'completo', 'autorizada', '<x/>')",
            DOCUMENTO,
            TENANT,
            CHAVE,
        )
        await conexao.execute(
            "insert into eventos_recebido (id, tenant_id, documento_recebido_id, tipo_evento, sequencia) "
            "values ($1, $2, $3, '610110', 1)",
            EVENTO,
            TENANT,
            DOCUMENTO,
        )
    finally:
        await conexao.close()


async def _apagar_eventos() -> None:
    conexao = await _conexao()
    try:
        await conexao.execute("delete from eventos_recebido")
    finally:
        await conexao.close()


async def _limpar() -> None:
    conexao = await _conexao()
    try:
        await conexao.execute("delete from tenants where id = $1", TENANT)
    finally:
        await conexao.close()


def test_migration_0070_sobe_confere_e_recusa_descer_com_dado() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    assert _rodar(_tabela_existe())
    assert _rodar(_colunas_de_reserva()) == set(TABELAS_DA_RESERVA)
    conferencia = _alembic("check")
    assert conferencia.returncode == 0, conferencia.stdout + conferencia.stderr

    _rodar(_semear())
    try:
        recusada = _alembic("downgrade", ANTERIOR)
        assert recusada.returncode != 0
        assert "downgrade recusado" in recusada.stderr + recusada.stdout
        assert _rodar(_tabela_existe())

        _rodar(_apagar_eventos())
        assert _alembic("downgrade", ANTERIOR).returncode == 0
        assert not _rodar(_tabela_existe())
        assert _rodar(_colunas_de_reserva()) == set()
        assert _alembic("upgrade", "head").returncode == 0
        assert _rodar(_tabela_existe())
    finally:
        _rodar(_limpar())
