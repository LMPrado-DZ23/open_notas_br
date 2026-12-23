"""Migration 0083 (consultas pontuais da distribuição DF-e, ONB-221): aditiva e reversível, com dado existente.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral: o controle gravado antes continua igual, ganha a
contagem vazia e sobrevive à descida.
"""

from __future__ import annotations

import subprocess
import sys
import uuid

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000008301")
CONTROLE = (
    "insert into dfe_distribuicao_controle (id, tenant_id, documento, cnpj, ambiente, ultimo_nsu) "
    "values (gen_random_uuid(), $1, 'nfe', '11444777000161', '2', '000000000000007')"
)


async def _executar(sql: str, *argumentos: object) -> list[asyncpg.Record]:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return await conexao.fetch(sql, *argumentos)
    finally:
        await conexao.close()


def _controle() -> dict[str, object]:
    (linha,) = _rodar(
        _executar("select * from dfe_distribuicao_controle where tenant_id = $1", TENANT)
    )
    return dict(linha)


def test_controle_existente_ganha_contagem_vazia_e_sobrevive_a_descida() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    _rodar(_executar("delete from tenants where id = $1", TENANT))
    assert _alembic("downgrade", "0068").returncode == 0
    try:
        _rodar(
            _executar(
                "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
                "values ($1, 'mig-0083', 'Migração 0083', 'mig0083', 'h-0083')",
                TENANT,
            )
        )
        _rodar(_executar(CONTROLE, TENANT))
        antes = _controle()
        assert "consultas_pontuais" not in antes

        subida = _alembic("upgrade", "head")
        assert subida.returncode == 0, subida.stderr
        assert _controle() == {**antes, "consultas_pontuais": "[]"}

        descida = _alembic("downgrade", "0068")
        assert descida.returncode == 0, descida.stderr
        assert _controle() == antes
    finally:
        _rodar(_executar("delete from tenants where id = $1", TENANT))
        assert _alembic("upgrade", "head").returncode == 0
