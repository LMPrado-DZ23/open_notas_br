"""Capacidades por modelo, ambiente e data em `GET /v2/capacidades` (ONB-R27-12) e a nota de 2027 que elas anunciam.

O que se declara é provado aqui mesmo: a nota do regime normal sem PIS e COFINS é recusada em 31/12/2026 e autorizada em
01/01/2027, na NF-e, pela mesma rota.
"""

from __future__ import annotations

import copy
import uuid
from datetime import date

import pytest
from app.contrato_v2.vigencias import capacidades_na_data
from lxml import etree

from tests.contrato_v2_comum import cabecalho
from tests.test_nfe_nfce_2027 import E1, JANEIRO, NS, _item, _pedido

NOTA = {
    "pis_cofins_opcional",
    "vitem_com_ibs_cbs",
    "tpRegimeIBSCBS",
    "cAtivSN",
    "preco_comercial_danfe",
    "nota_debito",
    "nota_credito",
}


async def _conteudos(cliente, tenant, **filtros) -> dict[str, dict]:
    resposta = await cliente.get("/v2/capacidades", params=filtros, headers=tenant["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    return {m["modelo"]: m["conteudo_fiscal"] for m in resposta.json()["modelos"]}


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_sem_data_diz_o_que_o_emissor_faz_e_desde_quando(cliente, tenant_pronto, modelo):
    """Quem lê sem filtro compara `desde` com a emissão da nota: `disponivel` diz só que o emissor sabe fazer."""
    conteudo = (await _conteudos(cliente, tenant_pronto))[modelo]
    assert conteudo["pis_cofins_opcional"]["disponivel"] is True
    assert conteudo["pis_cofins_opcional"]["desde"] == "2027-01-01"
    fonte = conteudo["pis_cofins_opcional"]["fonte"]
    assert "art. 542" in fonte
    assert "PIS e Cofins seguem devidos até 28/02/2027" in fonte and "23/12/2026" in fonte
    assert {nome for nome in NOTA if conteudo[nome]["disponivel"]} == {
        "pis_cofins_opcional",
        "vitem_com_ibs_cbs",
        "tpRegimeIBSCBS",
        "cAtivSN",
    }
    assert all(set(conteudo[nome]) == {"disponivel", "desde", "fonte"} for nome in NOTA)
    # O que já existia continua onde estava.
    assert conteudo["grupos"] and conteudo["indisponiveis"]


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao", "producao"])
@pytest.mark.parametrize(
    ("dia", "pis_cofins", "simples"),
    [
        ("2026-12-13", False, False),
        ("2026-12-14", False, True),
        ("2026-12-31", False, True),
        ("2027-01-01", True, True),
    ],
)
async def test_por_ambiente_e_data(cliente, tenant_pronto, ambiente, dia, pis_cofins, simples):
    conteudo = (await _conteudos(cliente, tenant_pronto, ambiente=ambiente, data=dia))["nfe"]
    for nome in ("pis_cofins_opcional", "vitem_com_ibs_cbs"):
        assert conteudo[nome]["disponivel"] is pis_cofins
        assert conteudo[nome]["desde"] == "2027-01-01"
    for nome in ("tpRegimeIBSCBS", "cAtivSN"):
        # A homologação recebeu os campos antes; a NT só dá a data da produção.
        assert conteudo[nome]["disponivel"] is (simples or ambiente != "producao")
        assert conteudo[nome]["desde"] == ("2026-12-14" if ambiente == "producao" else None)


async def test_nfse_nacional_diz_desde_quando_devolve_o_total(cliente, tenant_pronto):
    conteudos = await _conteudos(cliente, tenant_pronto, data="2027-01-01")
    total = conteudos["nfse-nacional"]["nfse_total_com_tributos"]
    assert (
        total["disponivel"] is True
        and total["desde"] == "2027-01-01"
        and "vTotNF" in total["fonte"]
    )
    # A capacidade só aparece no modelo de que ela fala.
    assert all(
        "nfse_total_com_tributos" not in (c or {})
        for m, c in conteudos.items()
        if m != "nfse-nacional"
    )
    assert all(
        "pis_cofins_opcional" not in (c or {})
        for m, c in conteudos.items()
        if m not in {"nfe", "nfce"}
    )


@pytest.mark.parametrize("filtro", [{"data": "2027-13-01"}, {"ambiente": "teste"}])
async def test_filtro_invalido_e_recusado(cliente, tenant_pronto, filtro):
    resposta = await cliente.get(
        "/v2/capacidades", params=filtro, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 422


def test_finalidades_com_o_nome_da_norma() -> None:
    """finNFe 5 é crédito e 6 é débito (NT 2025.002-RTC v1.61, Q01-20, exceção 1)."""
    declaradas = capacidades_na_data("nfe", ambiente="producao", data=date(2027, 1, 1))
    assert "finNFe 6" in declaradas["nota_debito"]["fonte"]
    assert "finNFe 5" in declaradas["nota_credito"]["fonte"]


def _nota(modelo: str, dh: str) -> dict:
    corpo = copy.deepcopy(_pedido([_item(E1)], dh, modelo="65" if modelo == "nfce" else "55"))
    assert corpo["emitente"]["crt"] == "3"
    assert not {"PIS", "COFINS"} & set(corpo["itens"][0])
    return {**corpo, "referencia": uuid.uuid4().hex}


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_nota_de_2027_do_regime_normal_sem_pis_e_cofins(cliente, tenant_pronto, modelo):
    corpo = _nota(modelo, JANEIRO)
    resposta = await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert resposta.status_code == 201, resposta.text
    xml = await cliente.get(
        f"/v2/{modelo}/documentos/{corpo['referencia']}/xml", headers=tenant_pronto["cabecalho"]
    )
    raiz = etree.fromstring(xml.content)
    assert raiz.find(f".//{NS}PIS") is None and raiz.find(f".//{NS}COFINS") is None
    assert raiz.findtext(f".//{NS}ICMSTot/{NS}vPIS") == "0.00"
    # O total da nota é o do pedido: vNF mais IBS e CBS.
    total = corpo["total"]["vNFTot_cents"]
    assert raiz.findtext(f".//{NS}total/{NS}vNFTot") == f"{total // 100}.{total % 100:02d}"


async def test_ultimo_minuto_de_2026_ainda_exige_pis_e_cofins(cliente, tenant_pronto):
    corpo = _nota("nfe", "2026-12-31T23:59:00-03:00")
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert resposta.status_code == 422
    assert "745" in resposta.text and "748" in resposta.text
