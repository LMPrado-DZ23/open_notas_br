"""Migration 0089: protocolo de 17 posições da NF-e e da NFC-e (`TProt` `[0-9]{15}|[0-9]{17}`), no banco dedicado."""

from __future__ import annotations

import subprocess
import sys
import uuid

from tests.test_migration_nf3e import _sql
from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar

TENANT = uuid.UUID("00000000-0000-0000-0000-000000008901")
DOCUMENTO = uuid.UUID("00000000-0000-0000-0000-000000008902")
LONGO = "35260000000000017"


async def _tamanhos() -> tuple[object, object, object]:
    consulta = (
        "select character_maximum_length from information_schema.columns "
        "where table_name = $1 and column_name = $2"
    )
    return (
        await _sql(consulta, "nfe_eventos", "protocolo_evento"),
        await _sql(consulta, "nfe_inutilizacoes", "protocolo"),
        await _sql(consulta, "documentos_recebidos", "protocolo"),
    )


async def _evento() -> None:
    await _sql(
        "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
        "values ($1, 'mig-0089', 'Migração 0089', 'mig0089', 'h-0089')",
        TENANT,
    )
    await _sql(
        "insert into fiscal_documents (id, tenant_id, tipo_documento, ambiente) "
        "values ($1, $2, 'nfce', 'homologacao')",
        DOCUMENTO,
        TENANT,
    )
    await _sql(
        "insert into nfe_eventos (id, tenant_id, fiscal_document_id, tipo_evento, sequencia, protocolo_evento) "
        "values ($1, $2, $3, '110300', 1, $4)",
        uuid.uuid4(),
        TENANT,
        DOCUMENTO,
        LONGO,
    )


def test_migration_0089_alarga_e_recusa_cortar_protocolo() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "0089").returncode == 0
    apagar = "delete from tenants where id = $1"
    _rodar(_sql(apagar, TENANT))
    try:
        assert _rodar(_tamanhos()) == (17, 17, 17)
        _rodar(_evento())
        recusada = _alembic("downgrade", "0091")
        assert recusada.returncode != 0 and "too long" in recusada.stderr
        assert _rodar(_tamanhos()) == (17, 17, 17)
        _rodar(_sql(apagar, TENANT))
        assert _alembic("downgrade", "0091").returncode == 0
        assert _rodar(_tamanhos()) == (16, 15, 15)
    finally:
        _rodar(_sql(apagar, TENANT))
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
