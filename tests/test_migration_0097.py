"""Migration 0097 (chaves por empresa, criação idempotente, autorização sem consumidor): ida e volta com dado existente.

Banco dedicado, como o roundtrip geral. O que se prova: chave e vínculo que já existiam atravessam a subida e a descida
sem mudar; o banco recusa o que o modelo não admite; o downgrade recusa enquanto houver credencial ou autorização nova.
"""

from __future__ import annotations

import subprocess
import sys
import uuid

import asyncpg
import pytest

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000009701")
PADRAO = uuid.UUID("00000000-0000-4000-8000-000000000001")
VINCULO = uuid.UUID("00000000-0000-0000-0000-000000009702")
FOTO = (
    "select t.api_key_hash || '|' || t.api_key_escopos::text || '|' || v.consumidor_id::text || '|' || v.chave_hash "
    "from tenants t join vinculos_consumidor v on v.tenant_id = t.id where t.id = $1"
)


async def _valor(sql: str, *argumentos: object) -> object:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return await conexao.fetchval(sql, *argumentos)
    finally:
        await conexao.close()


def _sql(sql: str, *argumentos: object) -> object:
    return _rodar(_valor(sql, *argumentos))


def _tabelas() -> object:
    return _sql(
        "select count(*) from pg_class where relname in ('chaves_tenant', 'criacoes_idempotentes') and relkind = 'r'"
    )


def _unicos() -> object:
    """Os índices únicos dos dois hashes, com o predicado: parcial na 0097, restrição comum antes."""
    return _sql(
        "select string_agg(indexname || ':' || (indexdef like '%IS NOT NULL%')::text, ' ' order by indexname) "
        "from pg_indexes where indexname in ('uq_tenants_api_key_hash', 'uq_vinculos_consumidor_chave_hash')"
    )


@pytest.fixture
def na_anterior():
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    descida = _alembic("downgrade", "0100")
    assert descida.returncode == 0, descida.stderr
    yield
    _sql("delete from tenants where id = $1", TENANT)
    assert _alembic("upgrade", "head").returncode == 0


def test_ida_e_volta_com_chave_e_vinculo_existentes(na_anterior) -> None:
    assert _tabelas() == 0
    _sql(
        "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash, api_key_escopos) "
        "values ($1, 'mig-0097', 'Migração 0097', 'mig0097', 'h-0097', '[\"leitura\"]')",
        TENANT,
    )
    _sql(
        "insert into vinculos_consumidor (id, consumidor_id, tenant_id, escopos, autorizado_por, chave_hash) "
        "values ($1, $2, $3, '[\"leitura\"]', 'mig0097', 'v-0097')",
        VINCULO,
        PADRAO,
        TENANT,
    )
    antes = _sql(FOTO, TENANT)

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    conferencia = _alembic("check")
    assert conferencia.returncode == 0, conferencia.stdout + conferencia.stderr
    assert _tabelas() == 2 and _sql(FOTO, TENANT) == antes
    assert _unicos() == "uq_tenants_api_key_hash:true uq_vinculos_consumidor_chave_hash:true"
    for repetida in (
        "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
        "select gen_random_uuid(), 'outra', nome, api_key_prefix, api_key_hash from tenants where id = $1",
        "insert into vinculos_consumidor (id, consumidor_slug, tenant_id, escopos, autorizado_por, chave_hash) "
        "values (gen_random_uuid(), 'outro', $1, '[]', 'x', 'v-0097')",
    ):
        with pytest.raises(asyncpg.UniqueViolationError):
            _sql(repetida, TENANT)

    nova = "insert into chaves_tenant (id, tenant_id, nome, prefixo, chave_hash, escopos, principal_anterior, expira_em) "
    recusadas = (
        (
            nova + "values (gen_random_uuid(), $1, 'n', 'p', 'h1', null, false, null)",
            "escopos_declarados",
        ),
        (
            nova + "values (gen_random_uuid(), $1, 'n', 'p', 'h1', null, true, null)",
            "anterior_com_prazo",
        ),
        (
            "insert into vinculos_consumidor (id, tenant_id, escopos, autorizado_por) "
            "values (gen_random_uuid(), $1, '[]', 'x')",
            "consumidor_ou_slug",
        ),
        (
            "insert into criacoes_idempotentes (id, chave_hash, impressao, prefixo, pedida_por, tenant_id, consumidor_criado_id) "
            f"values (gen_random_uuid(), 'c', 'i', 'p', 'q', $1, '{PADRAO}')",
            "um_recurso",
        ),
    )
    for comando, regra in recusadas:
        with pytest.raises(asyncpg.CheckViolationError, match=regra):
            _sql(comando, TENANT)

    # O registro de criação repetido da plataforma (sem consumidor) também é único.
    criacao = (
        "insert into criacoes_idempotentes (id, chave_hash, impressao, prefixo, pedida_por, tenant_id) "
        "values (gen_random_uuid(), 'c', 'i', 'p', 'q', $1)"
    )
    _sql(criacao, TENANT)
    with pytest.raises(asyncpg.UniqueViolationError):
        _sql(criacao, TENANT)

    _sql(
        nova + "values (gen_random_uuid(), $1, 'n', 'p', 'h1', '[\"leitura\"]', false, null)",
        TENANT,
    )
    recusada = _alembic("downgrade", "0100")
    assert recusada.returncode != 0 and "downgrade recusado" in recusada.stderr
    assert _tabelas() == 2 and _sql("select count(*) from chaves_tenant") == 1
    # A recusa desfaz a descida inteira: as logos, que vêm depois na cadeia, continuam.
    assert _sql("select to_regclass('logos_emitente') is not null") is True
    _sql("delete from chaves_tenant")

    pendente = (
        "insert into vinculos_consumidor (id, tenant_id, consumidor_slug, escopos, autorizado_por) "
        "values (gen_random_uuid(), $1, 'ninguem', '[]', 'x')"
    )
    _sql(pendente, TENANT)
    with pytest.raises(asyncpg.UniqueViolationError):
        _sql(pendente, TENANT)
    assert _alembic("downgrade", "0100").returncode != 0
    _sql("delete from vinculos_consumidor where consumidor_id is null")
    _sql("update tenants set revogacoes_a_registrar = '[{}]' where id = $1", TENANT)
    recusada = _alembic("downgrade", "0100")
    assert recusada.returncode != 0 and "1 empresa(s)" in recusada.stderr
    _sql("update tenants set revogacoes_a_registrar = null where id = $1", TENANT)

    descida = _alembic("downgrade", "0100")
    assert descida.returncode == 0, descida.stderr
    assert _tabelas() == 0 and _sql(FOTO, TENANT) == antes
    assert _unicos() == "uq_tenants_api_key_hash:false uq_vinculos_consumidor_chave_hash:false"
