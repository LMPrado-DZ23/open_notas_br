"""Toda migration nova tem de ser reversível — e provada, não declarada.

Regra do projeto: `upgrade → downgrade → upgrade` no banco dedicado (`notasbr_migracoes`), porque a suíte
usa `notasbr_test` e o apaga a cada execução. Aqui o alvo é a migration `0016` (numeração de NF-e): depois do
downgrade a tabela **não** pode existir, e depois do upgrade de novo ela volta.

Sem este teste, um `downgrade()` errado (esquecer um índice, dropar na ordem errada) só apareceria no dia em
que alguém precisasse reverter em produção.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import asyncpg
import pytest

from tests import suporte

RAIZ = Path(__file__).resolve().parent.parent
TABELA = "numeracao_nfe"
BANCO = suporte.nome_banco_migracoes()


def _dsn_administrativo() -> str:
    bruto = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or ""
    if not bruto:
        pytest.fail("defina TEST_DATABASE_URL ou DATABASE_URL para o teste de migrations")
    base = bruto.partition("?")[0]
    return base.rsplit("/", 1)[0] + "/postgres"


def _url_banco_dedicado() -> str:
    bruto = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or ""
    base = bruto.partition("?")[0]
    return base.rsplit("/", 1)[0] + f"/{BANCO}"


def _alembic(*args: str) -> subprocess.CompletedProcess[str]:
    ambiente = {
        **os.environ,
        "DATABASE_URL": _url_banco_dedicado(),
        "ENVIRONMENT": "test",
        "MASTER_ENCRYPTION_KEY": "",
        "LOG_LEVEL": "WARNING",
    }
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=RAIZ,
        env=ambiente,
        capture_output=True,
        text=True,
        timeout=180,
    )


async def _tabela_existe() -> bool:
    conexao = await asyncpg.connect(_dsn_administrativo().replace("+asyncpg", ""))
    try:
        banco = await conexao.fetchval("select 1 from pg_database where datname = $1", BANCO)
        if not banco:
            return False
    finally:
        await conexao.close()

    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return bool(
            await conexao.fetchval(
                "select 1 from information_schema.tables where table_name = $1", TABELA
            )
        )
    finally:
        await conexao.close()


def test_migration_0016_e_reversivel() -> None:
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
    assert _rodar(_tabela_existe()) is True, "após upgrade a tabela numeracao_nfe tem de existir"

    descida = _alembic("downgrade", "0015")
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_tabela_existe()) is False, "downgrade deixou a tabela numeracao_nfe para trás"

    subida_de_novo = _alembic("upgrade", "head")
    assert subida_de_novo.returncode == 0, subida_de_novo.stderr
    assert _rodar(_tabela_existe()) is True, "segundo upgrade não recriou a tabela"


def _rodar(coro):
    import asyncio

    return asyncio.run(coro)


async def _insere_endpoint_67() -> bool:
    """Tenta gravar uma linha de modelo 67; devolve se o CHECK aceitou. Não deixa a linha para trás."""
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        transacao = conexao.transaction()
        await transacao.start()
        try:
            await conexao.execute(
                "insert into webservices_sefaz (uf, ambiente, servico, url, versao_soap, fonte_url, "
                "modelo) values ('GO', '2', 'CTeRecepcaoOS', 'https://exemplo.invalido/os', '1.2', "
                "'https://exemplo.invalido/fonte', '67')"
            )
        except asyncpg.CheckViolationError:
            return False
        finally:
            await transacao.rollback()
        return True
    finally:
        await conexao.close()


def test_migration_0035_e_reversivel() -> None:
    """0035 amplia o CHECK de modelo para 67; o downgrade volta a recusar 67."""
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
    assert _rodar(_insere_endpoint_67()) is True, "após a 0035 o modelo 67 tem de ser aceito"

    descida = _alembic("downgrade", "0034")
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_insere_endpoint_67()) is False, "downgrade da 0035 deixou o 67 aceito"

    subida_de_novo = _alembic("upgrade", "head")
    assert subida_de_novo.returncode == 0, subida_de_novo.stderr
    assert _rodar(_insere_endpoint_67()) is True, "segundo upgrade não restaurou o CHECK ampliado"
