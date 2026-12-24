"""Simples Nacional x {ICMS, IPI, PIS, COFINS, ISS}: a parcela de cada tributo no DAS, pela rota real.

No Simples o ICMS, o IPI, o PIS, a COFINS e o ISS da operação própria são recolhidos no DAS (LC 123/2006,
art. 13, caput, e art. 18), repartidos pelos percentuais do Anexo da atividade. A prova é a rota
`POST /v1/tributario/simples/previa` com PostgreSQL real (o tenant é autenticado no banco) e casos
calculados à mão a partir das tabelas oficiais (`sources/oficiais/lc123/`, sha256 no manifesto):

| Anexo | Faixa 1 (RBT12 até 180.000) | Receita | DAS | Parcela |
|---|---|---|---|---|
| II (indústria) | 4,50%, sem dedução | 20.000,00 | 900,00 | IPI 7,50% = 67,50; ICMS 32% = 288,00; COFINS 11,51% = 103,59; PIS 2,49% = 22,41 |
| III (serviços) | 6,00%, sem dedução | 10.000,00 | 600,00 | ISS 33,50% = 201,00; COFINS 12,82% = 76,92; PIS 2,78% = 16,68 |

Os valores escolhidos não deixam resíduo de centavo (todas as parcelas são exatas), então nenhuma depende do
critério de desempate do maior resto. Fora do DAS (ICMS-ST e DIFAL, art. 13, §1º) e segregação de ST e de
receita monofásica são recusados com `SIMPLES_NAO_SUPORTADO`, nunca zero.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

ROTA = "/v1/tributario/simples/previa"


async def _previa(cliente, tenant, **pedido) -> dict:
    corpo = {"competencia": "2026-12", **pedido}
    resposta = await cliente.post(ROTA, json=corpo, headers=tenant["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


def _partes(corpo: dict) -> dict[str, str]:
    return {parte["tributo"]: parte["valor"] for parte in corpo["partilha"]}


async def test_anexo_ii_ipi_e_icms_no_das(cliente, tenant_pronto) -> None:
    """20.000,00 x 4,50% = 900,00; IPI 900 x 7,50% = 67,50; ICMS 900 x 32% = 288,00;
    COFINS 900 x 11,51% = 103,59; PIS 900 x 2,49% = 22,41."""
    corpo = await _previa(
        cliente, tenant_pronto, anexo="II", rbt12="120000.00", receita_mes="20000.00"
    )
    assert corpo["aliquota_efetiva"] == "4.5000"
    assert corpo["valor_devido"] == "900.00"
    partes = _partes(corpo)
    assert partes["IPI"] == "67.50"
    assert partes["ICMS"] == "288.00"
    assert partes["Cofins"] == "103.59"
    assert partes["PIS/Pasep"] == "22.41"
    assert sum(Decimal(v) for v in partes.values()) == Decimal("900.00")
    assert all(parte["ajuste_residuo"] == "0.00" for parte in corpo["partilha"])
    assert corpo["versao_regra"] and corpo["fontes"]


async def test_anexo_iii_iss_no_das(cliente, tenant_pronto) -> None:
    """10.000,00 x 6,00% = 600,00; ISS 600 x 33,50% = 201,00; COFINS 600 x 12,82% = 76,92;
    PIS 600 x 2,78% = 16,68."""
    corpo = await _previa(
        cliente, tenant_pronto, anexo="III", rbt12="150000.00", receita_mes="10000.00"
    )
    assert corpo["valor_devido"] == "600.00"
    partes = _partes(corpo)
    assert (partes["ISS"], partes["Cofins"], partes["PIS/Pasep"]) == ("201.00", "76.92", "16.68")
    assert "ICMS" not in partes and "IPI" not in partes
    assert sum(Decimal(v) for v in partes.values()) == Decimal("600.00")


@pytest.mark.parametrize(
    ("mudanca", "fora", "devido"),
    [
        # 20.000 x 4,5% = 900,00; sem ICMS (32%) sobram 68% = 612,00; sem PIS e Cofins (14%), 86% = 774,00.
        ({"substituicao_tributaria": True}, {"ICMS"}, "612.00"),
        ({"monofasico": True}, {"PIS/Pasep", "Cofins"}, "774.00"),
    ],
)
async def test_st_e_monofasica_saem_do_das(cliente, tenant_pronto, mudanca, fora, devido) -> None:
    resposta = await cliente.post(
        ROTA,
        json={
            "anexo": "II",
            "competencia": "2026-12",
            "rbt12": "120000.00",
            "receita_mes": "20000.00",
            **mudanca,
        },
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert corpo["valor_devido"] == devido
    nomes = {parte["tributo"] for parte in corpo["partilha"]}
    assert nomes == {"IRPJ", "CSLL", "Cofins", "PIS/Pasep", "CPP", "IPI", "ICMS"} - fora
    assert any("art. 18, §4º-A, I" in passo for passo in corpo["passos"])


async def test_receita_ausente_e_422_sem_valor(cliente, tenant_pronto) -> None:
    resposta = await cliente.post(
        ROTA,
        json={"anexo": "II", "competencia": "2026-12", "rbt12": "120000.00"},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422
    assert "valor_devido" not in resposta.json()


async def test_regime_simples_no_calculo_por_item_aponta_a_previa(cliente, tenant_pronto) -> None:
    resposta = await cliente.post(
        "/v1/tributario/regime/calcular",
        json={
            "regime": "simples_nacional",
            "tributos": ["ICMS"],
            "operacao": {"valor_produto": "1"},
        },
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422
    assert "/v1/tributario/simples/previa" in resposta.json()["detail"]
