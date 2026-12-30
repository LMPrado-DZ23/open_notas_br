"""O próximo número livre com muitas faixas inutilizadas: uma consulta só, com o contador da série travado."""

from __future__ import annotations

import uuid

import pytest
from app.db.models.invoice import NfeInutilizacao
from app.db.models.tenant import Tenant
from app.db.session import obter_engine
from app.nfe import numeracao
from sqlalchemy import event, insert

CNPJ = "11222333000181"
IDENTIDADE = {"emitente": CNPJ, "ambiente": "2", "serie": 7}


@pytest.fixture
async def tenant_id(sessao_db) -> uuid.UUID:
    tenant = Tenant(
        slug=f"faixas-{uuid.uuid4().hex[:8]}",
        nome="Faixas LTDA",
        api_key_prefix="fx",
        api_key_hash="7" * 16,
    )
    sessao_db.add(tenant)
    await sessao_db.flush()
    return tenant.id


async def _gravar(sessao, tenant_id: uuid.UUID, faixas: list[tuple[int, int]], **extra) -> None:
    comum = {
        "tenant_id": tenant_id,
        "cuf": "52",
        "ano": "26",
        "cnpj": CNPJ,
        "modelo": "55",
        "serie": "7",
        "justificativa": "falha no sistema do emissor",
        "xml_pedido": "<inutNFe><tpAmb>2</tpAmb></inutNFe>",
        "cstat": "102",
        **extra,
    }
    await sessao.execute(
        insert(NfeInutilizacao),
        [{**comum, "numero_inicial": str(de), "numero_final": str(ate)} for de, ate in faixas],
    )


@pytest.mark.parametrize(
    ("faixas", "livre"),
    [
        ([], 1),
        ([(2, 3)], 1),
        ([(1, 2), (3, 3), (4, 9)], 10),
        ([(1, 2), (4, 9)], 3),
        ([(1, 9), (2, 3), (10, 10), (12, 12)], 11),
        ([(1, 5), (1, 2), (6, 6), (20, 30)], 7),
        ([(1, 5), (3, 8), (9, 11), (14, 15), (18, 18)], 12),
    ],
)
async def test_o_primeiro_buraco_e_o_proximo_numero(sessao_db, tenant_id, faixas, livre) -> None:
    if faixas:
        await _gravar(sessao_db, tenant_id, faixas)
    assert await numeracao.proximo(sessao_db, tenant_id, **IDENTIDADE) == livre
    assert await numeracao.reservar(sessao_db, tenant_id, **IDENTIDADE) == livre
    # A partir do meio de uma faixa, o fim dela é que conta; os números já reservados não voltam.
    ocupados = {n for de, ate in faixas for n in range(de, ate + 1)}
    seguinte = next(n for n in range(livre + 1, 40) if n not in ocupados)
    assert await numeracao.reservar(sessao_db, tenant_id, **IDENTIDADE) == seguinte


async def test_so_as_faixas_da_sequencia_contam(sessao_db, tenant_id) -> None:
    await _gravar(sessao_db, tenant_id, [(1, 1)], cstat=None)
    for outra in (
        {"cnpj": "11444777000161"},
        {"serie": "8"},
        {"modelo": "65"},
        {"xml_pedido": "<inutNFe><tpAmb>1</tpAmb></inutNFe>"},
        {"cstat": "256"},
    ):
        await _gravar(sessao_db, tenant_id, [(2, 2)], **outra)
    assert await numeracao.reservar(sessao_db, tenant_id, **IDENTIDADE) == 2


async def test_duas_mil_faixas_vizinhas_custam_uma_consulta(sessao_db, tenant_id) -> None:
    await _gravar(sessao_db, tenant_id, [(n, n) for n in range(1, 2001)])
    consultas: list[str] = []

    def anotar(_conexao, _cursor, sql, *_resto) -> None:
        if "nfe_inutilizacoes" in sql:
            consultas.append(sql)

    motor = obter_engine().sync_engine
    event.listen(motor, "before_cursor_execute", anotar)
    try:
        assert await numeracao.reservar(sessao_db, tenant_id, **IDENTIDADE) == 2001
    finally:
        event.remove(motor, "before_cursor_execute", anotar)
    assert len(consultas) == 1
