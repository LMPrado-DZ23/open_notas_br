"""Apoio à suíte de testes: provisionamento do banco de teste.

Estratégia: os testes de integração rodam contra um PostgreSQL **real**, criado
neste módulo e migrado com `alembic upgrade head`. Testar contra SQLite
esconderia diferenças que só aparecem no banco de produção (JSONB, `now()`,
constraint nomeada, `ON DELETE CASCADE`), e testar com `create_all` deixaria a
migração sem cobertura — que é justamente o artefato que roda em produção.

Quando o PostgreSQL não está acessível, os testes de integração são pulados com
motivo explícito, nunca silenciosamente aprovados.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path

import app.db.models  # noqa: F401 - importa os modelos e registra as tabelas
from app.db.base import Base
from app.db.models.consumidor import CONSUMIDOR_PADRAO_ID, CONSUMIDOR_PADRAO_SLUG

RAIZ = Path(__file__).resolve().parent.parent

#: Banco administrativo de onde o banco de teste é criado.
DB_ADMIN_PADRAO = "postgresql+asyncpg://notasbr:notasbr@127.0.0.1:55434/notasbr"
NOME_BANCO_TESTE = "notasbr_test"
NOME_BANCO_MIGRACOES = "notasbr_migracoes"


def nome_banco_teste() -> str:
    """Retorna um nome de banco isolado, validado para uso em SQL de provisionamento."""
    nome = os.environ.get("TEST_DATABASE_NAME", NOME_BANCO_TESTE)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", nome):
        raise ValueError("TEST_DATABASE_NAME deve ser um identificador PostgreSQL simples")
    return nome


def nome_banco_migracoes() -> str:
    """Retorna o banco do roundtrip de migrations sem compartilhar estado entre checkouts."""
    nome = os.environ.get("BANCO_MIGRACOES", NOME_BANCO_MIGRACOES)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", nome):
        raise ValueError("BANCO_MIGRACOES deve ser um identificador PostgreSQL simples")
    return nome


#: Derivado do metadata, não escrito à mão. A lista fixa tinha 9 tabelas enquanto o
#: metadata tinha 14: os 5 nomes novos ficavam fora do TRUNCATE e dado vazava entre
#: testes. Um teste passava por causa da sobra do anterior — pior que falhar.
#: `RESTART IDENTITY CASCADE` já resolve a ordem, então não é preciso ordenar por FK.
TABELAS = tuple(sorted(Base.metadata.tables))


def url_admin() -> str:
    """URL do banco administrativo (sem o banco de teste)."""
    return os.environ.get("TEST_DATABASE_URL") or DB_ADMIN_PADRAO


def url_teste() -> str:
    """URL do banco de teste; `TEST_DATABASE_NAME` permite isolamento por checkout."""
    bruta = url_admin()
    base = bruta.rsplit("/", 1)[0]
    return f"{base}/{nome_banco_teste()}"


def dsn_asyncpg(url: str) -> str:
    """Converte a URL do SQLAlchemy no DSN que o asyncpg entende."""
    return url.replace("postgresql+asyncpg://", "postgresql://")


async def _criar_banco() -> None:
    import asyncpg

    conexao = await asyncpg.connect(dsn=dsn_asyncpg(url_admin()), timeout=5)
    try:
        existe = await conexao.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1", nome_banco_teste()
        )
        if not existe:
            # CREATE DATABASE não roda dentro de transação.
            await conexao.execute(f'CREATE DATABASE "{nome_banco_teste()}"')
    finally:
        await conexao.close()


def banco_disponivel() -> bool:
    """True se o PostgreSQL responde.

    Usa a própria conexão administrativa porque é a que o provisionamento exige.
    """
    import asyncpg

    async def _probe() -> bool:
        try:
            conexao = await asyncpg.connect(dsn=dsn_asyncpg(url_admin()), timeout=5)
        except Exception:
            return False
        try:
            return await conexao.fetchval("SELECT 1") == 1
        finally:
            await conexao.close()

    try:
        return asyncio.run(_probe())
    except Exception:
        return False


def provisionar_banco() -> None:
    """Cria o banco de teste e aplica todas as migrações.

    Síncrono de propósito: roda como fixture de sessão sem depender de event loop
    de teste, evitando conflito de escopo de loop.
    """
    asyncio.run(_criar_banco())

    ambiente = {
        **os.environ,
        "DATABASE_URL": url_teste(),
        "ENVIRONMENT": "test",
        "MASTER_ENCRYPTION_KEY": "",
        "LOG_LEVEL": "WARNING",
    }
    resultado = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=RAIZ,
        env=ambiente,
        capture_output=True,
        text=True,
        timeout=180,
    )
    if resultado.returncode != 0:
        raise RuntimeError(
            "falha ao aplicar migrações no banco de teste:\n"
            f"stdout: {resultado.stdout}\nstderr: {resultado.stderr}"
        )


async def limpar_tabelas(url: str) -> None:
    """Zera todas as tabelas entre testes, preservando o schema migrado."""
    import asyncpg

    conexao = await asyncpg.connect(dsn=dsn_asyncpg(url), timeout=10)
    try:
        await conexao.execute(
            "TRUNCATE TABLE " + ", ".join(f'"{t}"' for t in TABELAS) + " RESTART IDENTITY CASCADE"
        )
        # O consumidor padrão é dado da migration 0043, não do teste: o TRUNCATE o leva junto (é uma tabela do
        # metadata) e todo tenant novo aponta para ele pelo `DEFAULT` de `tenants.consumidor_id`.
        await conexao.execute(
            "INSERT INTO consumidores (id, slug, nome) VALUES ($1, $2, 'Consumidor padrão (teste)')",
            CONSUMIDOR_PADRAO_ID,
            CONSUMIDOR_PADRAO_SLUG,
        )
    finally:
        await conexao.close()


def soltar_aplicacoes() -> None:
    """Esvazia os caches de classificação de funções do FastAPI, que seguram cada aplicação criada.

    `fastapi.dependencies.models` guarda até 4.096 funções por identidade, e a rota do OpenAPI é uma função que
    referencia a aplicação. Em produção há uma só; na suíte, cada teste cria a sua, e o processo passava de 6 GB.
    """
    from fastapi.dependencies import models

    for valor in vars(models).values():
        if hasattr(valor, "cache_clear"):
            valor.cache_clear()
