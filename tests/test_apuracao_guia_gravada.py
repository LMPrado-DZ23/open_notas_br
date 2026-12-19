"""Guia sintética já gravada não é servida onde a simulação fiscal não vale."""

from __future__ import annotations

import pytest
from app.core.config import Settings, get_settings

from tests.test_apuracao import (  # noqa: F401 - fixtures
    COMPETENCIA,
    adapter_mock,
    cabecalho,
    emitir,
    preparar,
    tenant,
)


@pytest.mark.parametrize(
    "conf",
    [
        Settings(_env_file=None, environment="production", simulacao_fiscal_habilitada=True),
        Settings(_env_file=None, environment="test", simulacao_fiscal_habilitada=False),
    ],
    ids=["producao", "simulacao-desligada"],
)
async def test_guia_gravada_na_simulacao_nao_sai_em_leitura_nenhuma(
    cliente,
    app_teste,
    tenant,  # noqa: F811
    adapter_mock,  # noqa: F811
    conf: Settings,
) -> None:
    await preparar(cliente, tenant)
    await emitir(cliente, tenant, "apuracao-guia-velha", "200.00")
    pedido = {"competencia": COMPETENCIA, "provedor": "man"}
    criada = await cliente.post("/v1/apuracoes", json=pedido, headers=cabecalho(tenant))
    rota = f"/v1/apuracoes/{criada.json()['id']}"
    guia = (await cliente.post(f"{rota}/guia", headers=cabecalho(tenant))).json()
    simulado = (await cliente.get(rota, headers=cabecalho(tenant))).json()
    assert simulado["payload"]["guia"]["numero"] == simulado["guia_numero"] == guia["numero"]

    app_teste.dependency_overrides[get_settings] = lambda: conf
    detalhe = await cliente.get(rota, headers=cabecalho(tenant))
    lista = await cliente.get("/v1/apuracoes", headers=cabecalho(tenant))
    de_novo = await cliente.post("/v1/apuracoes", json=pedido, headers=cabecalho(tenant))

    assert (detalhe.status_code, lista.status_code, de_novo.status_code) == (200, 200, 409)
    for corpo in (detalhe.json(), lista.json()[0]):
        assert corpo["guia_numero"] is None
        assert corpo["linha_digitavel"] is None
        assert corpo["vencimento"] is None
    assert detalhe.json()["payload"]["avisos"] == simulado["payload"]["avisos"]
    for resposta in (detalhe, lista, de_novo):
        assert guia["numero"] not in resposta.text
        assert guia["linha_digitavel"] not in resposta.text
