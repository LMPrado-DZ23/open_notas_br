"""Migration 0090 (importação em lote da NFS-e): subida, descida e subida com dados, no banco dedicado."""

from __future__ import annotations

import subprocess
import sys
import uuid

from tests.test_migration_0088 import _sql
from tests.test_migration_roundtrip import RAIZ, _alembic

TENANT = uuid.UUID("00000000-0000-0000-0000-000000009001")
IMPORTACAO = uuid.UUID("00000000-0000-0000-0000-000000009002")


def _importar(estado: str) -> None:
    _sql(
        "insert into importacoes (id, tenant_id, solicitante, modelo, ambiente, emitente, municipio, nome_arquivo, "
        "arquivo_sha256, formato, codificacao, separador, colunas, colunas_ignoradas, linhas_em_branco, hash_previa, "
        "total_linhas, validas, valor_total_cents, estado) values ($1, $2, 'mig-0090', 'nfse-nacional', "
        "'homologacao', '{}', '3550308', 'a.csv', '', 'csv', 'utf-8', ';', '[]', '[]', 0, '', 1, 1, 100, $3)",
        IMPORTACAO,
        TENANT,
        estado,
    )
    _sql(
        "insert into importacao_linhas (id, importacao_id, tenant_id, linha, situacao, ja_existia, erros) "
        "values (gen_random_uuid(), $1, $2, 2, 'na_fila', false, '[]')",
        IMPORTACAO,
        TENANT,
    )


def _tabelas() -> int:
    return len(
        _sql("select 1 from pg_tables where tablename in ('importacoes', 'importacao_linhas')")
    )


def test_sobe_desce_e_sobe_sem_perder_linha_a_emitir() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    _sql("delete from tenants where id = $1", TENANT)
    _sql(
        "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
        "values ($1, 'mig-0090', 'Migração 0090', 'mig-0090', 'mig-0090')",
        TENANT,
    )
    try:
        _importar("confirmada")
        recusada = _alembic("downgrade", "0089")
        assert recusada.returncode != 0 and "1 importação(ões) em andamento" in recusada.stderr
        assert _sql("select count(*) from importacao_linhas where tenant_id = $1", TENANT) == [(1,)]
        # A recusa não deixa o banco na 0098 sem o índice dela: ele volta na subida.
        assert _alembic("upgrade", "head").returncode == 0
        assert _sql(
            "select 1 from pg_indexes where indexname = 'ix_fiscal_documents_chave_substituida'"
        )

        _sql("update importacoes set estado = 'concluida' where id = $1", IMPORTACAO)
        descida = _alembic("downgrade", "0089")
        assert descida.returncode == 0, descida.stderr
        assert _tabelas() == 0
        assert _sql("select slug from tenants where id = $1", TENANT) == [("mig-0090",)]

        subida = _alembic("upgrade", "head")
        assert subida.returncode == 0, subida.stderr
        _importar("previa")
        # Apagar o tenant leva a importação e as linhas dele.
        _sql("delete from tenants where id = $1", TENANT)
        assert _sql("select count(*) from importacao_linhas where tenant_id = $1", TENANT) == [(0,)]
    finally:
        _sql("delete from tenants where id = $1", TENANT)
        assert _alembic("upgrade", "head").returncode == 0
