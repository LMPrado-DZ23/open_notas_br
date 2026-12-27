"""Migration 0099 (índice da cadeia da venda em `documentos_v2`): sobe, desce e sobe com linhas, e a busca o usa."""

from __future__ import annotations

import subprocess
import sys
import uuid

from tests.test_migration_0088 import _sql
from tests.test_migration_roundtrip import RAIZ, _alembic

TENANT = uuid.UUID("00000000-0000-0000-0000-000000009901")
INDICE = "ix_documentos_v2_tenant_modelo_substitui"


def _definicao() -> str | None:
    linhas = _sql(
        "select pg_get_indexdef(i.indexrelid) from pg_index i join pg_class c on c.oid = i.indexrelid "
        "where c.relname = $1 and i.indisvalid",
        INDICE,
    )
    return str(linhas[0][0]) if linhas else None


def test_o_indice_da_cadeia_sobe_desce_e_e_usado() -> None:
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
    try:
        descida = _alembic("downgrade", "0084")
        assert descida.returncode == 0, descida.stderr
        assert _definicao() is None
        _sql(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            "values ($1, 'mig-0099', 'Migração 0099', 'mig-0099', 'mig-0099')",
            TENANT,
        )
        _sql(
            "insert into documentos_v2 (id, tenant_id, modelo, referencia, hash_pedido, substitui_referencia, ambiente, "
            "estado, calculo) select gen_random_uuid(), $1, 'nfe', 'ref-' || n, 'h', 'ref-' || (n - 1), 'homologacao', "
            "'rejeitado', '{}' from generate_series(1, 3000) n",
            TENANT,
        )
        subida = _alembic("upgrade", "head")
        assert subida.returncode == 0, subida.stderr
        definicao = _definicao()
        assert definicao is not None and "(tenant_id, modelo, substitui_referencia)" in definicao
        _sql("analyze documentos_v2")
        plano = "\n".join(
            str(linha[0])
            for linha in _sql(
                "explain select * from documentos_v2 where tenant_id = $1 and modelo = 'nfe' "
                "and substitui_referencia in ('ref-1500')",
                TENANT,
            )
        )
        assert INDICE in plano, plano
    finally:
        _sql("delete from tenants where id = $1", TENANT)
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
