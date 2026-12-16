"""Migration 0048 (`nfse_lotes_municipais`): reversível, e o downgrade recusa perder protocolo de lote.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. Com um lote registrado, desfazer a 0048 apagaria o
protocolo de notas que o município ainda pode gerar; sem lote, a tabela some e volta.
"""

from __future__ import annotations

import subprocess
import sys
import uuid

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000004801")
LOTE = uuid.UUID("00000000-0000-0000-0000-000000004802")
ANTERIOR = "0047"


async def _conectar() -> asyncpg.Connection:
    return await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))


async def _tabela_existe() -> bool:
    conexao = await _conectar()
    try:
        return bool(
            await conexao.fetchval(
                "select 1 from information_schema.tables where table_name = 'nfse_lotes_municipais'"
            )
        )
    finally:
        await conexao.close()


async def _registrar_lote() -> None:
    conexao = await _conectar()
    try:
        await conexao.execute(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            "values ($1, 'mig-0048', 'Migração 0048', 'mig0048', 'h-0048') on conflict (id) do nothing",
            TENANT,
        )
        await conexao.execute(
            "insert into nfse_lotes_municipais (id, tenant_id, idempotency_key, codigo_ibge, ambiente, "
            "numero_lote, status, protocolo, itens, payload, prestador) values "
            "($1, $2, 'mig-0048-lote', '9999901', 'homologacao', 1, 'enviado', 'P1', '[]'::jsonb, "
            "'{}'::jsonb, '{}'::jsonb)",
            LOTE,
            TENANT,
        )
    finally:
        await conexao.close()


async def _limpar() -> None:
    conexao = await _conectar()
    try:
        if await conexao.fetchval(
            "select 1 from information_schema.tables where table_name = 'nfse_lotes_municipais'"
        ):
            await conexao.execute("delete from nfse_lotes_municipais where id = $1", LOTE)
        await conexao.execute("delete from tenants where id = $1", TENANT)
    finally:
        await conexao.close()


def test_migration_0048_e_reversivel_e_nao_desce_com_lote_registrado() -> None:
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
        assert _rodar(_tabela_existe()) is True
        _rodar(_registrar_lote())

        recusada = _alembic("downgrade", ANTERIOR)
        assert recusada.returncode != 0
        assert "lote(s) municipal(is) registrado(s)" in recusada.stderr
        assert _rodar(_tabela_existe()) is True, "downgrade recusado não pode desfazer nada"
    finally:
        _rodar(_limpar())

    descida = _alembic("downgrade", ANTERIOR)
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_tabela_existe()) is False

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert _rodar(_tabela_existe()) is True
