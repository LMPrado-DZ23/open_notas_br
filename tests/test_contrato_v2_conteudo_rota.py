"""`/v2` com conteúdo fiscal completo (ONB-100 a ONB-102, ONB-110): da rota ao XML autorizado em simulação."""

from __future__ import annotations

import uuid

import pytest
from lxml import etree

from tests import nfe_conteudo_comum as c
from tests.contrato_v2_comum import cabecalho

NS = "{http://www.portalfiscal.inf.br/nfe}"


def _corpo(nome: str) -> tuple[dict, str]:
    construir, modelo = c.CENARIOS[nome]
    corpo = construir()
    corpo["referencia"] = uuid.uuid4().hex
    return corpo, "nfce" if modelo == "65" else "nfe"


async def _emitir(cliente, tenant, corpo, modelo):
    return await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )


async def test_capacidades_descrevem_o_conteudo_fiscal_aceito(cliente, tenant_pronto):
    corpo = (await cliente.get("/v2/capacidades", headers=tenant_pronto["cabecalho"])).json()
    por_modelo = {m["modelo"]: m for m in corpo["modelos"]}
    conteudo = por_modelo["nfe"]["conteudo_fiscal"]
    assert any(g.startswith("ICMS") for g in conteudo["grupos"])
    assert {"capacidade": "finNFe=5", "motivo": "nota de crédito (tpNFCredito)"} in conteudo[
        "indisponiveis"
    ]
    assert por_modelo["cte"]["conteudo_fiscal"]["tributos"] == "pedido"
    assert por_modelo["gtve"]["conteudo_fiscal"] is None


@pytest.mark.parametrize(
    ("nome", "grupo"),
    [("st_mva", "ICMS10"), ("ibs_cbs", "IBSCBSTot"), ("nfce_pagamentos", "vTroco")],
)
async def test_cenario_completo_autoriza_e_o_xml_tem_o_grupo(cliente, tenant_pronto, nome, grupo):
    corpo, modelo = _corpo(nome)
    resposta = await _emitir(cliente, tenant_pronto, corpo, modelo)
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado"
    xml = await cliente.get(
        f"/v2/{modelo}/documentos/{corpo['referencia']}/xml", headers=tenant_pronto["cabecalho"]
    )
    assert xml.status_code == 200
    assert etree.fromstring(xml.content).find(f".//{NS}{grupo}") is not None


@pytest.mark.parametrize(
    "destinatario",
    [
        {"documento": "11144477735"},
        {"documento": "11444777000161"},
        {"idEstrangeiro": "PASS123456"},
    ],
    ids=["cpf", "cnpj", "estrangeiro"],
)
async def test_nfce_com_consumidor_sem_nome_autoriza_na_simulacao(
    cliente, tenant_pronto, destinatario
):
    """Revisão do PR #174 (P2-a): consumidor só com documento passa na conversão **e** na emissão."""
    corpo, modelo = _corpo("nfce_pagamentos")
    corpo["destinatario"] = {**destinatario, "indIEDest": "9"}
    resposta = await _emitir(cliente, tenant_pronto, corpo, modelo)
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado"


async def test_grupo_nao_montado_responde_409_com_a_capacidade(cliente, tenant_pronto):
    corpo, modelo = _corpo("venda_interna")
    corpo["retirada"] = {"xLgr": "Rua"}
    resposta = await _emitir(cliente, tenant_pronto, corpo, modelo)
    assert resposta.status_code == 409
    assert resposta.json()["detalhes"][0]["capacidade"] == "retirada"


async def test_total_divergente_responde_422_com_o_campo(cliente, tenant_pronto):
    corpo, modelo = _corpo("st_mva")
    corpo["total"]["vST_cents"] += 1
    resposta = await _emitir(cliente, tenant_pronto, corpo, modelo)
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "TOTAL_DIVERGENTE"
    assert resposta.json()["detalhes"][0]["tag"] == "vST"
