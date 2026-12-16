"""Migration 0075 (regularização da NFC-e pelo worker): duas colunas anuláveis e um índice parcial, e volta.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral: subida, descida até a anterior e subida de novo, com
`alembic check` limpo no topo (o modelo e a migration descrevem o mesmo esquema).
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado


def _anterior() -> str:
    caminho = RAIZ / "alembic" / "versions" / "0075_regularizacao_nfce_worker.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0075", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    assert modulo.revision == "0075"
    return str(modulo.down_revision)


async def _colunas() -> set[str]:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        linhas = await conexao.fetch(
            "select column_name from information_schema.columns "
            "where table_name = 'documentos_contingencia'"
        )
        indices = await conexao.fetch(
            "select indexname from pg_indexes where tablename = 'documentos_contingencia'"
        )
        return {linha[0] for linha in linhas} | {linha[0] for linha in indices}
    finally:
        await conexao.close()


def test_migration_0075_e_reversivel_e_o_modelo_confere() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    novos = {"proxima_tentativa", "prazo_avisado_em", "ix_documentos_contingencia_regularizacao"}
    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert novos <= _rodar(_colunas())
    conferencia = _alembic("check")
    assert conferencia.returncode == 0, conferencia.stdout + conferencia.stderr

    descida = _alembic("downgrade", _anterior())
    assert descida.returncode == 0, descida.stderr
    assert not novos & _rodar(_colunas())

    de_novo = _alembic("upgrade", "head")
    assert de_novo.returncode == 0, de_novo.stderr
    assert novos <= _rodar(_colunas())
