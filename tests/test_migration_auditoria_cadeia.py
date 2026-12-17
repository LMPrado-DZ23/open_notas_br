"""Migration 0064 (trilha encadeada, ADR 0041): marco das linhas antigas, sem reescrita, e descida que não perde prova.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. O que se prova:

1. a subida **não reescreve** a tabela (o `relfilenode` de `auditoria_eventos` é o mesmo antes e depois: colunas
   nulas sem default são só catálogo) e não toca nas linhas antigas — elas seguem sem hash, contadas no marco;
2. depois da subida, linha sem elo não entra nem por SQL direto;
3. a descida recusa com evento encadeado ou com dado eliminado, sem desfazer nada; sem eles, desce e volta.
"""

from __future__ import annotations

import subprocess
import sys
import uuid

import asyncpg
import pytest

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

ANTERIOR = "0075"


async def _sql(comando: str, *args: object) -> object:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return await conexao.fetchval(comando, *args)
    finally:
        await conexao.close()


async def _executar(*comandos: str) -> None:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        async with conexao.transaction():
            for comando in comandos:
                await conexao.execute(comando)
    finally:
        await conexao.close()


def _legado(quantidade: int, *, sem_trigger: bool = False) -> None:
    """Linhas sem elo. Depois da 0064 só entram com os triggers fora (como um restore antigo)."""
    prefixo = ("set local session_replication_role = replica",) if sem_trigger else ()
    _rodar(
        _executar(
            *prefixo,
            *(
                "insert into auditoria_eventos (id, acao, recurso_tipo, ator) "
                f"values ('{uuid.uuid4()}', 'antigo', 'teste', 'chave-antiga')"
                for _ in range(quantidade)
            ),
        )
    )


def _relfilenode() -> object:
    return _rodar(_sql("select relfilenode from pg_class where relname = 'auditoria_eventos'"))


def _limpar() -> None:
    """Esvazia a trilha (TRUNCATE não dispara trigger de linha) e as tabelas da 0064, se existirem."""
    _rodar(
        _executar(
            "truncate auditoria_eventos",
            "do $$ begin if to_regclass('auditoria_cadeias') is not null then "
            "truncate auditoria_cadeias, auditoria_marcos; end if; end $$",
        )
    )


def test_migration_0064_marca_o_legado_sem_reescrever_e_recusa_descer_com_prova() -> None:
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
    try:
        descida = _alembic("downgrade", ANTERIOR)
        assert descida.returncode == 0, descida.stderr
        _legado(3)
        antes = _relfilenode()

        subida = _alembic("upgrade", "0064")
        assert subida.returncode == 0, subida.stderr
        assert _relfilenode() == antes, "a 0064 reescreveu auditoria_eventos"
        assert _rodar(_sql("select legado_total from auditoria_marcos where id = 1")) == 3
        assert _rodar(_sql("select count(*) from auditoria_eventos where hash is null")) == 3
        with pytest.raises(asyncpg.RestrictViolationError, match="sem elo"):
            _legado(1)

        # Só legado: desce (as linhas antigas cabem no esquema anterior) e sobe de novo.
        assert _alembic("downgrade", ANTERIOR).returncode == 0
        assert _rodar(_sql("select to_regclass('auditoria_cadeias')")) is None
        assert _alembic("upgrade", "0064").returncode == 0

        # Evento encadeado: a descida recusa e não desfaz nada.
        nova = uuid.uuid4()
        _rodar(
            _executar(
                "insert into auditoria_eventos (id, acao, recurso_tipo, ator, cadeia_id, seq, hash_anterior, hash, "
                f"versao_hash, chave_id, compromisso_pessoal) values ('{uuid.uuid4()}', 'x', 'y', 'z', '{nova}', 1, "
                f"'{'0' * 64}', '{'a' * 64}', 1, 'x', '{'b' * 64}')"
            )
        )
        recusada = _alembic("downgrade", ANTERIOR)
        assert recusada.returncode != 0
        assert "evento(s) de auditoria encadeado(s)" in recusada.stderr
        assert _rodar(_sql("select count(*) from auditoria_cadeias")) == 1

        # Dado pessoal eliminado numa linha antiga: o `ator NOT NULL` da 0017 não comporta, a descida recusa.
        _limpar()
        _legado(1, sem_trigger=True)
        _rodar(
            _executar(
                "select set_config('auditoria.eliminacao', 'autorizada', true)",
                "update auditoria_eventos set ator = null, recurso_id = null, detalhe = null, sal = null, "
                "pessoais_eliminados_em = now()",
            )
        )
        recusada = _alembic("downgrade", ANTERIOR)
        assert recusada.returncode != 0
        assert "dado pessoal eliminado" in recusada.stderr
    finally:
        _limpar()
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
