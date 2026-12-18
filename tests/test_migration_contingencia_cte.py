"""Migration 0047 (contingência do CT-e e do CT-e OS): amplia o `CHECK` de modelo lendo o atual, e volta.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. O que se prova:

1. a subida **lê** o `CHECK` vigente: um modelo que outro lote tenha posto nele (aqui, `'59'` de mentira) continua
   lá depois da 0047, junto com 57 e 67 — a migration não recria uma lista fixa;
2. a descida tira só 57 e 67, mantendo o resto;
3. com linha de CT-e em contingência, a descida recusa e não desfaz nada.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import uuid

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000005101")
DOCUMENTO = uuid.UUID("00000000-0000-0000-0000-000000005102")
LINHA = uuid.UUID("00000000-0000-0000-0000-000000005103")
CHAVE = "52261211222333000181570010000000012000000013"


def _anterior_a_0047() -> str:
    """`down_revision` lido do arquivo: o teste acompanha o reencadeamento na integração."""
    caminho = RAIZ / "alembic" / "versions" / "0047_contingencia_cte.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0047", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    assert modulo.revision == "0047"
    return str(modulo.down_revision)


async def _sql(comando: str, *args: object) -> object:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return await conexao.fetchval(comando, *args)
    finally:
        await conexao.close()


def _modelos() -> set[str]:
    definicao = _rodar(
        _sql(
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conname = 'ck_documentos_contingencia_modelo'"
        )
    )
    return set(re.findall(r"'([0-9]{2})'", str(definicao)))


def _lista(modelos: set[str]) -> str:
    return ",".join(f"'{modelo}'" for modelo in sorted(modelos))


async def _executar(comandos: str) -> None:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        await conexao.execute(comandos)
    finally:
        await conexao.close()


def _check(modelos: str) -> None:
    _rodar(
        _executar(
            "alter table documentos_contingencia drop constraint ck_documentos_contingencia_modelo; "
            "alter table documentos_contingencia add constraint ck_documentos_contingencia_modelo "
            f"check (modelo in ({modelos}))"
        )
    )


async def _semear_cte() -> None:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        await conexao.execute(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            "values ($1, 'mig-0047', 'Migração 0047', 'mig0047', 'h-0047')",
            TENANT,
        )
        await conexao.execute(
            "insert into fiscal_documents (id, tenant_id, tipo_documento, ambiente, chave) "
            "values ($1, $2, 'cte', 'homologacao', $3)",
            DOCUMENTO,
            TENANT,
            CHAVE,
        )
        await conexao.execute(
            "insert into documentos_contingencia (id, tenant_id, fiscal_document_id, modelo, chave, tp_emis, "
            "uf, ambiente, autorizador, emitido_em) "
            "values ($1, $2, $3, '57', $4, '2', 'GO', '2', 'normal', now())",
            LINHA,
            TENANT,
            DOCUMENTO,
            CHAVE,
        )
    finally:
        await conexao.close()


async def _limpar() -> None:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        # A linha some em cascata com o tenant (FK com CASCADE).
        await conexao.execute("delete from tenants where id = $1", TENANT)
    finally:
        await conexao.close()


def test_migration_0047_le_o_check_atual_e_e_reversivel() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    anterior = _anterior_a_0047()
    assert _alembic("upgrade", "head").returncode == 0
    _rodar(_limpar())
    try:
        descida = _alembic("downgrade", anterior)
        assert descida.returncode == 0, descida.stderr
        antes = _modelos()
        assert {"55", "58", "65"} <= antes and not {"57", "67"} & antes
        _check(_lista(antes | {"59"}))  # outro lote ampliou o CHECK antes da 0047

        subida = _alembic("upgrade", "0047")
        assert subida.returncode == 0, subida.stderr
        assert _modelos() == antes | {"57", "59", "67"}

        assert _alembic("downgrade", anterior).returncode == 0
        assert _modelos() == antes | {"59"}

        _check(_lista(antes))
        # Até a 0047, não até o head: migration posterior que também amplie o CHECK (a 0059 da NF3e ou a 0055 da DC-e) desce
        # junto na mesma transação recusada e mudaria a conta abaixo.
        assert _alembic("upgrade", "0047").returncode == 0
        _rodar(_semear_cte())
        # Migrations posteriores (a 0052 do BP-e põe '63') também ampliam o CHECK: compara com o que está nele.
        na_cabeca = _modelos()
        assert {"57", "67"} <= na_cabeca
        recusada = _alembic("downgrade", anterior)
        assert recusada.returncode != 0
        assert "documento(s) de CT-e/CT-e OS em contingência" in recusada.stderr
        assert _modelos() == na_cabeca, "downgrade recusado não desfaz nada"
    finally:
        _rodar(_limpar())
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
