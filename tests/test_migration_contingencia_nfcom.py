"""Migration 0058 (contingência da NFCom): amplia o `CHECK` de modelo com 62 lendo o atual, e volta.

Mesmo desenho da 0047 (`tests/test_migration_contingencia_cte.py`), em banco dedicado:

1. a subida **lê** o `CHECK` vigente: um modelo que outro lote tenha posto nele (o `'66'` da NF3e, migration 0059)
   continua lá depois da 0058 — a ordem entre as duas não importa;
2. a descida tira só o 62;
3. com NFCom em contingência, a descida recusa e não desfaz nada.
"""

from __future__ import annotations

import subprocess
import sys

from tests.test_migration_contingencia_cte import (
    DOCUMENTO,
    LINHA,
    TENANT,
    _check,
    _executar,
    _limpar,
    _lista,
    _modelos,
)
from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar

CHAVE = "43261211222333000181620010000000012012345671"


async def _semear_nfcom() -> None:
    await _executar(
        "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
        f"values ('{TENANT}', 'mig-0058', 'Migração 0058', 'mig0058', 'h-0058'); "
        "insert into fiscal_documents (id, tenant_id, tipo_documento, ambiente, chave) "
        f"values ('{DOCUMENTO}', '{TENANT}', 'nfcom', 'homologacao', '{CHAVE}'); "
        "insert into documentos_contingencia (id, tenant_id, fiscal_document_id, modelo, chave, tp_emis, "
        "uf, ambiente, autorizador, emitido_em) "
        f"values ('{LINHA}', '{TENANT}', '{DOCUMENTO}', '62', '{CHAVE}', '2', 'RS', '2', 'normal', now())"
    )


def test_migration_0058_le_o_check_atual_e_e_reversivel() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    _rodar(_limpar())
    try:
        descida = _alembic("downgrade", "0049")
        assert descida.returncode == 0, descida.stderr
        antes = _modelos()
        assert {"55", "57", "58", "65", "67"} <= antes and "62" not in antes
        _check(_lista(antes | {"66"}))  # a NF3e (0059) ampliou o CHECK antes da 0058

        subida = _alembic("upgrade", "0058")
        assert subida.returncode == 0, subida.stderr
        assert _modelos() == antes | {"62", "66"}

        assert _alembic("downgrade", "0049").returncode == 0
        assert _modelos() == antes | {"66"}

        _check(_lista(antes))
        assert _alembic("upgrade", "0058").returncode == 0
        _rodar(_semear_nfcom())
        recusada = _alembic("downgrade", "0049")
        assert recusada.returncode != 0
        assert "NFCom em contingência" in recusada.stderr
        assert _modelos() == antes | {"62"}, "downgrade recusado não desfaz nada"
    finally:
        _rodar(_limpar())
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
