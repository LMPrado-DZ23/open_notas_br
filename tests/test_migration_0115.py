"""Migration 0115 (serviços, origem das credenciais): ida e volta com dado existente, no banco dedicado.

O que se prova: credencial, chave e consumidor suspenso que já existiam atravessam sem mudar e sem origem nem autor presumidos; o
downgrade recusa enquanto houver serviço ou troca registrada.
"""

from __future__ import annotations

import subprocess
import sys
import uuid

import asyncpg
import pytest

from tests.test_migration_0097 import _sql
from tests.test_migration_roundtrip import RAIZ, _alembic

CONSUMIDOR = uuid.UUID("00000000-0000-0000-0000-000000011501")
CREDENCIAL = uuid.UUID("00000000-0000-0000-0000-000000011502")
TENANT = uuid.UUID("00000000-0000-0000-0000-000000011503")
SERVICO = uuid.UUID("00000000-0000-0000-0000-000000011504")
FOTO = (
    "select c.status || '|' || k.chave_hash || '|' || t.api_key_hash from consumidores c "
    "join credenciais_consumidor k on k.consumidor_id = c.id join tenants t on t.consumidor_id = c.id where c.id = $1"
)
TABELAS = (
    "select count(*) from pg_class where relkind = 'r' "
    "and relname in ('servicos', 'chaves_servico', 'encerramentos_credenciais')"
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
    descida = _alembic("downgrade", "0115-1")
    assert descida.returncode == 0, descida.stderr
    yield
    assert _alembic("upgrade", "head").returncode == 0
    _sql("delete from tenants where id = $1", TENANT)
    _sql("delete from consumidores where id = $1", CONSUMIDOR)
    _sql("delete from servicos where id = $1", SERVICO)


def test_ida_e_volta_com_credencial_e_consumidor_suspenso(na_anterior) -> None:
    assert _sql(TABELAS) == 0
    _sql(
        "insert into consumidores (id, slug, nome, status) values ($1, 'mig-0115', 'Migração', 'suspenso')",
        CONSUMIDOR,
    )
    _sql(
        "insert into credenciais_consumidor (id, consumidor_id, nome, prefixo, chave_hash, escopos) "
        "values ($1, $2, 'n', 'nbc_mig', 'h-0115', '[]')",
        CREDENCIAL,
        CONSUMIDOR,
    )
    _sql(
        "insert into tenants (id, slug, nome, consumidor_id, api_key_prefix, api_key_hash) "
        "values ($1, 'mig-0115', 'Migração', $2, 'nb_mig', 't-0115')",
        TENANT,
        CONSUMIDOR,
    )
    antes = _sql(FOTO, CONSUMIDOR)

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    conferencia = _alembic("check")
    assert conferencia.returncode == 0, conferencia.stdout + conferencia.stderr
    assert _sql(TABELAS) == 3 and _sql(FOTO, CONSUMIDOR) == antes
    presumidos = (
        "select num_nonnulls(c.suspenso_por, c.servico_id, c.webhook_origem, k.origem, k.primeiro_uso_em, t.api_key_origem, "
        "t.webhook_origem) "
        "from consumidores c join credenciais_consumidor k on k.consumidor_id = c.id "
        "join tenants t on t.consumidor_id = c.id where c.id = $1"
    )
    assert _sql(presumidos, CONSUMIDOR) == 0
    with pytest.raises(asyncpg.CheckViolationError, match="suspenso_por"):
        _sql("update consumidores set suspenso_por = 'outro' where id = $1", CONSUMIDOR)

    _sql("insert into servicos (id, nome, criado_por) values ($1, 'mig-0115', 'teste')", SERVICO)
    _sql("update consumidores set servico_id = $2 where id = $1", CONSUMIDOR, SERVICO)
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        _sql("delete from servicos where id = $1", SERVICO)
    recusada = _alembic("downgrade", "0115-1")
    assert recusada.returncode != 0 and "servicos tem 1 linha(s)" in recusada.stderr
    _sql("update consumidores set servico_id = null where id = $1", CONSUMIDOR)
    _sql("delete from servicos where id = $1", SERVICO)

    _sql(
        "insert into encerramentos_credenciais (id, consumidor_id, chave_hash, impressao, credencial_id, resultado) "
        "values (gen_random_uuid(), $1, 'c', 'i', $2, '{}')",
        CONSUMIDOR,
        CREDENCIAL,
    )
    recusada = _alembic("downgrade", "0115-1")
    assert recusada.returncode != 0 and "encerramentos_credenciais tem 1" in recusada.stderr
    _sql("delete from encerramentos_credenciais")

    descida = _alembic("downgrade", "0115-1")
    assert descida.returncode == 0, descida.stderr
    assert _sql(TABELAS) == 0 and _sql(FOTO, CONSUMIDOR) == antes
