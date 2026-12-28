"""Migration 0098 (índice da chave que o documento substitui): reversível, com documento gravado antes dela."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import uuid

import asyncpg
import pytest
from app.db.models.invoice import CHAVE_SUBSTITUIDA

from tests.test_migration_0083 import _executar
from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000009801")
CHAVE = "52261211222333000181570010000000011000000019"
INDICE = "select indexdef from pg_indexes where indexname = 'ix_fiscal_documents_chave_substituida'"


def _apagar() -> None:
    _rodar(_executar("delete from tenants where id = $1", TENANT))


@pytest.fixture(autouse=True)
def _na_0090():
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    _apagar()
    assert _alembic("downgrade", "0090").returncode == 0
    _rodar(
        _executar(
            "insert into tenants (id, slug, nome, api_key_hash, api_key_prefix) "
            "values ($1, 'm0098', 'm0098', 'm0098', 'm0098')",
            TENANT,
        )
    )
    yield
    _apagar()
    assert _alembic("upgrade", "head").returncode == 0


def test_0098_acha_a_substituta_gravada_antes_dela_e_desce_sem_perder_dado() -> None:
    for xml in (
        f"<CTe><infCteSub><chCte>{CHAVE}</chCte></infCteSub></CTe>",
        f"<NFCom><gSub><chNFCom>{CHAVE}</chNFCom><motSub>01</motSub></gSub></NFCom>",
        f"<CTe><infDoc><chCTe>{CHAVE}</chCTe></infDoc></CTe>",
        None,
    ):
        _rodar(
            _executar(
                "insert into fiscal_documents (id, tenant_id, xml_assinado) values (gen_random_uuid(), $1, $2)",
                TENANT,
                xml,
            )
        )
    antes = _rodar(_executar("select id from fiscal_documents where tenant_id = $1", TENANT))
    assert _rodar(_executar(INDICE)) == []

    assert _alembic("upgrade", "0098").returncode == 0
    (indice,) = _rodar(_executar(INDICE))
    assert "WHERE" in indice["indexdef"]
    achadas = _rodar(
        _executar(
            f"select 1 from fiscal_documents where tenant_id = $1 and {CHAVE_SUBSTITUIDA} = $2",
            TENANT,
            CHAVE,
        )
    )
    assert len(achadas) == 2

    assert _alembic("downgrade", "0090").returncode == 0
    assert _rodar(_executar(INDICE)) == []
    depois = _rodar(_executar("select id from fiscal_documents where tenant_id = $1", TENANT))
    assert sorted(depois) == sorted(antes)


def test_0098_troca_o_indice_invalido_que_uma_criacao_interrompida_deixou() -> None:
    nome = "ix_fiscal_documents_chave_substituida"
    _rodar(_executar(f"create index {nome} on fiscal_documents (tenant_id)"))
    _rodar(
        _executar(f"update pg_index set indisvalid = false where indexrelid = '{nome}'::regclass")
    )
    resultado = _alembic("upgrade", "0098")
    assert resultado.returncode == 0, resultado.stderr
    ((valido, definicao),) = _rodar(
        _executar(
            "select indisvalid, pg_get_indexdef(indexrelid) from pg_index "
            f"where indexrelid = '{nome}'::regclass"
        )
    )
    assert valido and "Sub><ch" in definicao


@pytest.mark.parametrize(("de", "comando"), [("0090", "upgrade"), ("0098", "downgrade")])
def test_0098_nao_bloqueia_a_escrita(de: str, comando: str) -> None:
    """Com uma transação aberta na frente, a migration espera; a escrita que chega depois não entra na fila dela."""
    gravar = "insert into fiscal_documents (id, tenant_id) values (gen_random_uuid(), $1)"
    esperando = (
        "select count(*) from pg_stat_activity where datname = current_database() "
        "and wait_event_type = 'Lock' and query ilike '%index%fiscal_documents_chave_substituida%' "
        "and pid <> pg_backend_pid()"
    )

    async def cena() -> None:
        dsn = _url_banco_dedicado().replace("+asyncpg", "")
        aberta, outra = await asyncpg.connect(dsn), await asyncpg.connect(dsn)
        try:
            transacao = aberta.transaction()
            await transacao.start()
            await aberta.execute(gravar, TENANT)
            migration = asyncio.create_task(
                asyncio.to_thread(_alembic, comando, "0098" if comando == "upgrade" else "0090")
            )
            async with asyncio.timeout(120):
                while not await outra.fetchval(esperando):
                    assert not migration.done(), migration.result().stderr
                    await asyncio.sleep(0.05)
            await outra.execute("set lock_timeout = '2s'")
            await outra.execute(gravar, TENANT)
            await transacao.commit()
            assert (await migration).returncode == 0
        finally:
            await aberta.close()
            await outra.close()

    assert _alembic("upgrade", de).returncode == 0
    _rodar(cena())
