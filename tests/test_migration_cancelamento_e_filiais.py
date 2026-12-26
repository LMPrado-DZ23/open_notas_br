"""Migrations 0077 (cancelamento pendente, ONB-030) e 0078 (configuração da NFS-e por prestador, ONB-071).

Banco dedicado, com as linhas que a versão anterior gravava; ida e volta.
"""

from __future__ import annotations

import uuid

import asyncpg
import pytest

from tests import test_migration_numeracao_identidade as base
from tests.test_migration_roundtrip import _alembic

_sql = base._sql
tenant = base.tenant


def _documento_v2(tenant_id: uuid.UUID, estado: str, *eventos: tuple[str, str]) -> uuid.UUID:
    documento = uuid.uuid4()
    _sql(
        "insert into documentos_v2 (id, tenant_id, modelo, referencia, hash_pedido, ambiente, estado, calculo) "
        "values ($1, $2, 'nfe', $3, 'h', 'homologacao', $4, '{}')",
        documento,
        tenant_id,
        documento.hex,
        estado,
    )
    for tipo, situacao in eventos:
        _sql(
            "insert into eventos_v2 (id, tenant_id, documento_id, tipo, idempotencia, hash_pedido, estado) "
            "values ($1, $2, $3, $4, $5, 'h', $6)",
            uuid.uuid4(),
            tenant_id,
            documento,
            tipo,
            uuid.uuid4().hex,
            situacao,
        )
    return documento


def _estados() -> dict[uuid.UUID, str]:
    return {linha["id"]: linha["estado"] for linha in _sql("select id, estado from documentos_v2")}


def test_onb_030_cancelamento_antigo_sem_desfecho_passa_a_pendente_e_volta(tenant) -> None:
    assert _alembic("upgrade", "0076").returncode == 0
    casos = {
        _documento_v2(tenant, "autorizado", ("cancelamento", "situacao_incerta")): "pendente",
        _documento_v2(
            tenant,
            "autorizado",
            ("cancelamento", "nao_registrado"),
            ("cancelamento_substituicao", "situacao_incerta"),
        ): "pendente",
        _documento_v2(tenant, "autorizado", ("carta_correcao", "situacao_incerta")): "autorizado",
        _documento_v2(tenant, "autorizado", ("cancelamento", "rejeitado")): "autorizado",
        _documento_v2(tenant, "autorizado"): "autorizado",
        _documento_v2(tenant, "cancelado", ("cancelamento", "situacao_incerta")): "cancelado",
        # O 631 do transporte: pendente sem evento incerto, antes e depois.
        _documento_v2(tenant, "cancelamento_pendente", ("cancelamento", "registrado")): "pendente",
    }
    antes = _estados()
    assert _alembic("upgrade", "0077").returncode == 0
    nomes = {"pendente": "cancelamento_pendente"}
    assert _estados() == {doc: nomes.get(estado, estado) for doc, estado in casos.items()}
    assert _alembic("downgrade", "0076").returncode == 0
    assert _estados() == antes


def _config(
    tenant_id: uuid.UUID, cnpj: str | None, proximo: int, municipio: str = "5208707"
) -> None:
    _sql(
        "insert into tenant_fiscal_configs "
        "(id, tenant_id, municipio_ibge, cnpj_prestador, regime_tributario, serie_dps, proximo_numero_dps) "
        "values ($1, $2, $3, $4, 1, '1', $5)",
        uuid.uuid4(),
        tenant_id,
        municipio,
        cnpj,
        proximo,
    )


def _configs() -> list[tuple[str, str | None, int]]:
    return [
        (c["municipio_ibge"], c["cnpj_prestador"], c["proximo_numero_dps"])
        for c in _sql(
            "select municipio_ibge, cnpj_prestador, proximo_numero_dps from tenant_fiscal_configs "
            "order by municipio_ibge, cnpj_prestador nulls first"
        )
    ]


def test_onb_071_a_segunda_filial_cabe_e_a_configuracao_antiga_fica_como_esta(tenant) -> None:
    assert _alembic("upgrade", "0077").returncode == 0
    _config(tenant, None, 7)
    _config(tenant, base.MATRIZ, 41, municipio="3550308")
    with pytest.raises(asyncpg.UniqueViolationError):
        _config(tenant, base.FILIAL, 1, municipio="3550308")
    antes = _configs()

    assert _alembic("upgrade", "0078").returncode == 0
    assert _configs() == antes
    _config(tenant, base.FILIAL, 1, municipio="3550308")
    for repetida in (None, "5208707"), (base.MATRIZ, "3550308"):
        with pytest.raises(asyncpg.UniqueViolationError):
            _config(tenant, repetida[0], 1, municipio=repetida[1])

    descida = _alembic("downgrade", "0077")
    assert descida.returncode != 0 and "mais de um prestador" in descida.stderr
    _sql("delete from tenant_fiscal_configs where cnpj_prestador = $1", base.FILIAL)
    assert _alembic("downgrade", "0077").returncode == 0
    assert _configs() == antes
