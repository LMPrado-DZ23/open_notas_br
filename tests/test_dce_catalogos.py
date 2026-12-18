"""A DC-e (99) nos filtros e nas listas de modelos, exercitada pela rota: contingência, capacidades, rejeições e MCP.

Os nomes dos esquemas dela no OpenAPI ficam em `tests/test_dfe_servicos_esquemas.py` e `tests/test_bpe_catalogos.py`.
"""

from __future__ import annotations

import pytest

from tests.test_mcp import _chamar


@pytest.fixture
def cab(tenant_pronto) -> dict[str, str]:
    return tenant_pronto["cabecalho"]


async def test_filtros_das_rotas_aceitam_o_99(cliente, cab) -> None:
    contingencia = await cliente.get("/v1/contingencia", params={"modelo": "99"}, headers=cab)
    assert (contingencia.status_code, contingencia.json()) == (200, [])
    capacidades = await cliente.get("/v1/capacidades", params={"modelo": "99"}, headers=cab)
    assert capacidades.status_code == 200, capacidades.text
    (documento,) = capacidades.json()["documentos"]
    assert documento["nome"] == "DC-e (99)" and documento["operacoes"]
    rejeicoes = await cliente.get("/v1/rejeicoes", params={"modelo": "99"}, headers=cab)
    assert rejeicoes.status_code == 200 and "451" in rejeicoes.text


async def test_mcp_responde_o_mesmo_que_as_rotas(cliente, cab) -> None:
    erro, pela_ferramenta = await _chamar(cliente, cab, "consultar_capacidades", modelo="99")
    direto = (await cliente.get("/v1/capacidades?modelo=99", headers=cab)).json()
    assert (erro, pela_ferramenta) == (False, direto)
    erro, rejeicao = await _chamar(cliente, cab, "consultar_rejeicao", modelo="99", codigo="451")
    assert not erro and rejeicao["codigo"] == "451", rejeicao


def test_descricao_dos_filtros_cita_o_99(app_teste) -> None:
    rotas = app_teste.openapi()["paths"]
    for rota in ("/v1/capacidades", "/v1/rejeicoes"):
        filtro = next(p for p in rotas[rota]["get"]["parameters"] if p["name"] == "modelo")
        assert "99" in filtro["description"], rota
