"""Migration 0059 (contingência da NF3e): amplia o `CHECK` de modelo lendo o atual, e volta.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. O que se prova:

1. a subida **lê** o `CHECK` vigente: um modelo que outro lote tenha posto nele (aqui, `'62'`, o da NFCom, feita em
   paralelo) continua lá depois da 0059, junto com o 66 — a migration não recria uma lista fixa;
2. a descida tira só o 66, mantendo o resto;
3. com linha de NF3e em contingência, a descida recusa e não desfaz nada.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import uuid

import asyncpg

from tests.test_migration_contingencia_cte import _check, _lista, _modelos
from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000005901")
DOCUMENTO = uuid.UUID("00000000-0000-0000-0000-000000005902")
LINHA = uuid.UUID("00000000-0000-0000-0000-000000005903")
CHAVE = "43261211222333000181660010000000012000000013"


def _anterior_a_0059() -> str:
    """`down_revision` lido do arquivo: o teste acompanha o reencadeamento na integração."""
    caminho = RAIZ / "alembic" / "versions" / "0059_contingencia_nf3e.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0059", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    assert modulo.revision == "0059"
    return str(modulo.down_revision)


async def _executar(comando: str, *args: object) -> None:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        await conexao.execute(comando, *args)
    finally:
        await conexao.close()


async def _semear_nf3e() -> None:
    await _executar(
        "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
        "values ($1, 'mig-0059', 'Migração 0059', 'mig0059', 'h-0059')",
        TENANT,
    )
    await _executar(
        "insert into fiscal_documents (id, tenant_id, tipo_documento, ambiente, chave) "
        "values ($1, $2, 'nf3e', 'homologacao', $3)",
        DOCUMENTO,
        TENANT,
        CHAVE,
    )
    await _executar(
        "insert into documentos_contingencia (id, tenant_id, fiscal_document_id, modelo, chave, tp_emis, "
        "uf, ambiente, autorizador, emitido_em) "
        "values ($1, $2, $3, '66', $4, '2', 'RS', '2', 'normal', now())",
        LINHA,
        TENANT,
        DOCUMENTO,
        CHAVE,
    )


def test_migration_0059_le_o_check_atual_e_e_reversivel() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    anterior = _anterior_a_0059()
    assert _alembic("upgrade", "head").returncode == 0
    _rodar(_executar("delete from tenants where id = $1", TENANT))
    try:
        descida = _alembic("downgrade", anterior)
        assert descida.returncode == 0, descida.stderr
        antes = _modelos()
        assert {"55", "57", "58", "65", "67"} <= antes and "66" not in antes
        _check(_lista(antes | {"62"}))  # a NFCom ampliou o CHECK antes da 0059

        subida = _alembic("upgrade", "0059")
        assert subida.returncode == 0, subida.stderr
        assert _modelos() == antes | {"62", "66"}

        assert _alembic("downgrade", anterior).returncode == 0
        assert _modelos() == antes | {"62"}

        _check(_lista(antes))
        assert _alembic("upgrade", "0059").returncode == 0
        _rodar(_semear_nf3e())
        recusada = _alembic("downgrade", anterior)
        assert recusada.returncode != 0
        assert "NF3e em contingência" in recusada.stderr
        assert _modelos() == antes | {"66"}, "downgrade recusado não desfaz nada"
    finally:
        _rodar(_executar("delete from tenants where id = $1", TENANT))
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
