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
import uuid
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


_TENANT_0036 = "00000000-0000-0000-0000-000000000036"
_DOCUMENTOS_0036 = {
    # id do documento -> (tipo, cstat do encerramento) — só MDF-e com encerramento aceito ganha a data.
    "00000000-0000-0000-0000-0000000036a1": ("mdfe", "135"),
    "00000000-0000-0000-0000-0000000036a2": ("mdfe", "631"),
    "00000000-0000-0000-0000-0000000036a3": ("mdfe", "609"),
    "00000000-0000-0000-0000-0000000036a4": ("cte", "135"),
}


async def _semear_0036() -> None:
    """MDF-e com encerramento aceito, duplicado (631), rejeitado, e um CT-e com o mesmo código de evento."""
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        # O banco dedicado sobrevive entre execuções: a semente da rodada anterior sai antes.
        tenant = uuid.UUID(_TENANT_0036)
        await conexao.execute("delete from nfe_eventos where tenant_id = $1", tenant)
        await conexao.execute("delete from fiscal_documents where tenant_id = $1", tenant)
        await conexao.execute("delete from tenants where id = $1", tenant)
        await conexao.execute(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            "values ($1, 'mig-0036', 'Migração 0036', 'mig0036', 'x')",
            uuid.UUID(_TENANT_0036),
        )
        for numero, (documento_id, (tipo, cstat)) in enumerate(_DOCUMENTOS_0036.items(), start=1):
            await conexao.execute(
                "insert into fiscal_documents (id, tenant_id, tipo_documento, chave) values ($1, $2, $3, $4)",
                uuid.UUID(documento_id),
                uuid.UUID(_TENANT_0036),
                tipo,
                f"{numero:044d}",
            )
            await conexao.execute(
                "insert into nfe_eventos (id, tenant_id, fiscal_document_id, tipo_evento, sequencia, cstat, "
                "created_at) values ($1, $2, $3, '110112', 1, $4, '2026-12-03T10:00:00-03:00')",
                uuid.uuid4(),
                uuid.UUID(_TENANT_0036),
                uuid.UUID(documento_id),
                cstat,
            )
    finally:
        await conexao.close()


async def _estado_0036() -> dict[str, object]:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        tabelas = {
            linha["table_name"]
            for linha in await conexao.fetch(
                "select table_name from information_schema.tables where table_name like 'dfe_distribuicao_%'"
            )
        }
        tem_coluna = bool(
            await conexao.fetchval(
                "select 1 from information_schema.columns where table_name = 'fiscal_documents' "
                "and column_name = 'encerrado_em'"
            )
        )
        encerrados: dict[str, bool] = {}
        if tem_coluna:
            for linha in await conexao.fetch(
                "select id, encerrado_em from fiscal_documents where tenant_id = $1",
                uuid.UUID(_TENANT_0036),
            ):
                encerrados[str(linha["id"])] = linha["encerrado_em"] is not None
        return {"tabelas": tabelas, "coluna": tem_coluna, "encerrados": encerrados}
    finally:
        await conexao.close()


def test_migration_0036_e_reversivel_e_marca_encerrados_existentes() -> None:
    """0036: `encerrado_em` (com a data dos encerramentos já aceitos) e as tabelas de distribuição DF-e."""
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr

    # Chega a 0035 vindo de qualquer ponto: sobe tudo e desce uma (o banco dedicado não é zerado).
    no_topo = _alembic("upgrade", "head")
    assert no_topo.returncode == 0, no_topo.stderr
    ate_0035 = _alembic("downgrade", "0035")
    assert ate_0035.returncode == 0, ate_0035.stderr
    _rodar(_semear_0036())

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    estado = _rodar(_estado_0036())
    assert estado["tabelas"] == {"dfe_distribuicao_controle", "dfe_distribuicao_documentos"}
    assert estado["encerrados"] == {
        "00000000-0000-0000-0000-0000000036a1": True,
        "00000000-0000-0000-0000-0000000036a2": True,
        "00000000-0000-0000-0000-0000000036a3": False,
        "00000000-0000-0000-0000-0000000036a4": False,
    }

    descida = _alembic("downgrade", "0035")
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_estado_0036()) == {"tabelas": set(), "coluna": False, "encerrados": {}}

    subida_de_novo = _alembic("upgrade", "head")
    assert subida_de_novo.returncode == 0, subida_de_novo.stderr
    assert _rodar(_estado_0036())["coluna"] is True
