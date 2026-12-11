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


async def _sql(*comandos: str):
    """Executa os comandos no banco dedicado e devolve o resultado do último (`fetchval`)."""
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        for comando in comandos[:-1]:
            await conexao.execute(comando)
        return await conexao.fetchval(comandos[-1])
    finally:
        await conexao.close()


def _preparar_banco() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr


_TENANT = (
    "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) values "
    "('{id}', 'mig-{id}', 'Migracao', 'pref', md5('{id}'))"
)


def _existe(tabela: str, coluna: str | None = None) -> str:
    if coluna is None:
        return f"select count(*) from information_schema.tables where table_name = '{tabela}'"
    return (
        "select count(*) from information_schema.columns "
        f"where table_name = '{tabela}' and column_name = '{coluna}'"
    )


def test_migration_0036_e_reversivel_com_dados() -> None:
    """0036 cria `inutilizacoes_v2`; o downgrade a remove mesmo com linha gravada, e o upgrade a recria."""
    import uuid

    _preparar_banco()
    assert _alembic("upgrade", "head").returncode == 0
    tenant = uuid.uuid4()
    gravadas = _rodar(
        _sql(
            _TENANT.format(id=tenant),
            "insert into inutilizacoes_v2 (id, tenant_id, modelo, referencia, hash_pedido, ambiente, "
            f"estado) values ('{uuid.uuid4()}', '{tenant}', 'nfe', 'ref0036', '{'0' * 64}', "
            "'simulacao', 'homologada')",
            "select count(*) from inutilizacoes_v2",
        )
    )
    assert gravadas == 1

    descida = _alembic("downgrade", "0035")
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_sql(_existe("inutilizacoes_v2"))) == 0, "downgrade deixou inutilizacoes_v2"

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert _rodar(_sql(_existe("inutilizacoes_v2"))) == 1, "segundo upgrade não recriou a tabela"


def test_migration_0037_e_reversivel_com_dados() -> None:
    """0037 cria `credenciais_nfce` e `tenants.producao_modelos`; o downgrade tira os dois com dados gravados."""
    import uuid

    _preparar_banco()
    assert _alembic("upgrade", "head").returncode == 0
    tenant = uuid.uuid4()
    gravadas = _rodar(
        _sql(
            _TENANT.format(id=tenant),
            f"update tenants set producao_modelos = '[\"nfe\"]', "
            "webhook_secret_anterior_selado = '\\x01'::bytea, "
            f"webhook_secret_rotacionado_em = now() where id = '{tenant}'",
            "insert into credenciais_nfce (id, tenant_id, uf, ambiente, id_token, csc_selado) "
            f"values ('{uuid.uuid4()}', '{tenant}', 'GO', '2', '1', '\\x00'::bytea)",
            "select count(*) from credenciais_nfce",
        )
    )
    assert gravadas == 1

    descida = _alembic("downgrade", "0036")
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_sql(_existe("credenciais_nfce"))) == 0
    assert _rodar(_sql(_existe("tenants", "producao_modelos"))) == 0
    assert _rodar(_sql(_existe("tenants", "webhook_secret_anterior_selado"))) == 0
    assert _rodar(_sql(_existe("tenants", "webhook_secret_rotacionado_em"))) == 0
    # A 0036 continua lá: o downgrade da 0037 não desfaz a anterior.
    assert _rodar(_sql(_existe("inutilizacoes_v2"))) == 1

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert _rodar(_sql(_existe("credenciais_nfce"))) == 1
    assert _rodar(_sql(_existe("tenants", "producao_modelos"))) == 1
    assert _rodar(_sql(_existe("tenants", "webhook_secret_rotacionado_em"))) == 1
