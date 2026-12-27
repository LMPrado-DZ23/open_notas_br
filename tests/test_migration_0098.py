"""Migration 0098 (índice da chave que o documento substitui): reversível, com documento gravado antes dela."""

from __future__ import annotations

import subprocess
import sys
import uuid

from app.db.models.invoice import CHAVE_SUBSTITUIDA

from tests.test_migration_0083 import _executar
from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar

TENANT = uuid.UUID("00000000-0000-0000-0000-000000009801")
CHAVE = "52261211222333000181570010000000011000000019"
INDICE = "select indexdef from pg_indexes where indexname = 'ix_fiscal_documents_chave_substituida'"


def _apagar() -> None:
    _rodar(_executar("delete from tenants where id = $1", TENANT))


def test_0098_acha_a_substituta_gravada_antes_dela_e_desce_sem_perder_dado() -> None:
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
    assert _alembic("downgrade", "0084").returncode == 0
    try:
        _rodar(
            _executar(
                "insert into tenants (id, slug, nome, api_key_hash, api_key_prefix) "
                "values ($1, 'm0098', 'm0098', 'm0098', 'm0098')",
                TENANT,
            )
        )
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

        assert _alembic("downgrade", "0084").returncode == 0
        assert _rodar(_executar(INDICE)) == []
        depois = _rodar(_executar("select id from fiscal_documents where tenant_id = $1", TENANT))
        assert sorted(depois) == sorted(antes)
    finally:
        _apagar()
        assert _alembic("upgrade", "head").returncode == 0
