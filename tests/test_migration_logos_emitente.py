"""Migration 0105 (logos do emitente): sobe, desce com dado e sobe de novo, no banco dedicado."""

from __future__ import annotations

import subprocess
import sys
import uuid

import asyncpg
import pytest

from tests.test_migration_auditoria_cadeia import _executar, _sql
from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar

ANTERIOR = "0097"


def _logo(tenant: str) -> None:
    _rodar(
        _executar(
            "insert into logos_emitente (id, tenant_id, documento, imagem, sha256, formato, largura, altura, "
            f"bytes_recebidos) values ('{uuid.uuid4()}', '{tenant}', '11222333000181', '\\x00', "
            f"'{'a' * 64}', 'PNG', 1, 1, 1)"
        )
    )


def test_migration_0105_sobe_desce_com_dado_e_sobe() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    tenant = str(uuid.uuid4())
    try:
        _rodar(
            _executar(
                "insert into tenants (id, slug, nome, status, api_key_prefix, api_key_hash) values "
                f"('{tenant}', 'lg-{tenant[:8]}', 'LG', 'ativo', 'nb_x', '{uuid.uuid4().hex * 2}')"
            )
        )
        _logo(tenant)
        with pytest.raises(asyncpg.UniqueViolationError):
            _logo(tenant)

        descida = _alembic("downgrade", ANTERIOR)
        assert descida.returncode == 0, descida.stderr
        assert _rodar(_sql("select to_regclass('logos_emitente')")) is None
        assert _rodar(_sql(f"select count(*) from tenants where id = '{tenant}'")) == 1

        assert _alembic("upgrade", "0105").returncode == 0
        _logo(tenant)
        _rodar(_executar(f"delete from tenants where id = '{tenant}'"))
        assert _rodar(_sql("select count(*) from logos_emitente")) == 0
    finally:
        _rodar(_executar(f"delete from tenants where id = '{tenant}'"))
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
