"""Migration 0079 (regime com vigência): duas colunas anuláveis, dado existente intacto, e a volta."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import uuid

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

NOVAS = {"regime_inicio", "regimes_anteriores"}


def _anterior() -> str:
    caminho = RAIZ / "alembic" / "versions" / "0079_regime_com_vigencia.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0079", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    return str(modulo.down_revision)


async def _consultar(comando: str, *valores: object) -> list[asyncpg.Record]:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return await conexao.fetch(comando, *valores)
    finally:
        await conexao.close()


def _colunas() -> set[str]:
    linhas = _rodar(
        _consultar(
            "select column_name from information_schema.columns where table_name = 'tenant_fiscal_configs'"
        )
    )
    return {linha[0] for linha in linhas}


def test_migration_0079_preserva_o_cadastro_e_recusa_perder_vigencia_declarada() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    # O banco pode vir vazio ou já no topo: sobe e volta à anterior, em que o dado existente é gravado.
    assert (subida := _alembic("upgrade", "head")).returncode == 0, subida.stderr
    _rodar(_consultar("delete from tenants"))
    assert (descida := _alembic("downgrade", _anterior())).returncode == 0, descida.stderr
    assert not NOVAS & _colunas()
    tenant, config = uuid.uuid4(), uuid.uuid4()
    _rodar(
        _consultar(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) values ($1, 'm79', 'M79', 'p', 'h')",
            tenant,
        )
    )
    _rodar(
        _consultar(
            "insert into tenant_fiscal_configs (id, tenant_id, municipio_ibge, regime_tributario, optante_mei, "
            "serie_dps, proximo_numero_dps) values ($1, $2, '3550308', 1, true, '1', 42)",
            config,
            tenant,
        )
    )

    assert (subida := _alembic("upgrade", "head")).returncode == 0, subida.stderr
    assert _colunas() >= NOVAS
    conferencia = _alembic("check")
    assert conferencia.returncode == 0, conferencia.stdout + conferencia.stderr
    (linha,) = _rodar(_consultar("select * from tenant_fiscal_configs where id = $1", config))
    assert (linha["optante_mei"], linha["proximo_numero_dps"]) == (True, 42)
    assert linha["regime_inicio"] is None and linha["regimes_anteriores"] is None

    _rodar(_consultar("update tenant_fiscal_configs set regime_inicio = '2026-01-01'"))
    recusada = _alembic("downgrade", _anterior())
    assert recusada.returncode != 0 and "downgrade da 0079 recusado" in recusada.stderr
    _rodar(_consultar("update tenant_fiscal_configs set regime_inicio = null"))
    assert (descida := _alembic("downgrade", _anterior())).returncode == 0, descida.stderr
    assert not NOVAS & _colunas()
    (linha,) = _rodar(_consultar("select * from tenant_fiscal_configs where id = $1", config))
    assert linha["proximo_numero_dps"] == 42
    assert (de_novo := _alembic("upgrade", "head")).returncode == 0, de_novo.stderr
    _rodar(_consultar("delete from tenants"))
