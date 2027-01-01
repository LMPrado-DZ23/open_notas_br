"""Toda linha da planilha de adesão tem município do IBGE, ou está declarada sem par."""

from __future__ import annotations

import json

import pytest
from app.cadastro import municipios
from app.danfse import localidades

from tests.nfe_comum import tenant_com_escopo
from tests.test_preflight import CNPJ, _empresa

#: Bom Jesus de Goiás, aderente; Santa Terezinha/BA, fora do Emissor Nacional. Nas duas a grafia diverge.
ADERENTE, FORA = "5203500", "2928505"

DADOS = json.loads(municipios.EQUIVALENCIAS.read_text(encoding="utf-8"))
IBGE = json.loads(localidades.ARQUIVO.read_text(encoding="utf-8"))
PLANILHA = json.loads(municipios.ARQUIVO.read_text(encoding="utf-8"))["municipios"]


def test_toda_linha_da_planilha_tem_par_ou_esta_declarada() -> None:
    achados = [m for i in IBGE if (m := municipios.por_ibge(i["codigo_ibge"])) is not None]
    com_par = {(m.uf, m.nome) for m in achados}
    declaradas = {(s["uf"], s["nome_planilha"]) for s in DADOS["sem_par"]}

    assert len(com_par) == len(achados), "dois municípios do IBGE na mesma linha"
    assert {(p["uf"], p["municipio"]) for p in PLANILHA} - com_par == declaradas


def test_cada_par_e_necessario_e_confere_com_as_duas_tabelas() -> None:
    linhas = {(p["uf"], p["municipio"]) for p in PLANILHA}
    codigos = [par["codigo_ibge"] for par in DADOS["pares"]]

    assert len(codigos) == len(set(codigos))
    for par in DADOS["pares"]:
        assert localidades.municipio(par["codigo_ibge"]) == (par["nome_ibge"], par["uf"])
        assert (par["uf"], par["nome_planilha"]) in linhas
        # Par que o nome já resolve é entrada velha.
        assert municipios._sem_acento(par["nome_ibge"]) != municipios._sem_acento(
            par["nome_planilha"]
        )
        assert par["motivo"].strip()


@pytest.fixture
async def tenant(cliente, sessao_db) -> dict:
    dados = await tenant_com_escopo(cliente)
    await _empresa(sessao_db, dados["tenant"]["id"])
    return dados


@pytest.mark.parametrize(
    ("codigo", "emissao", "rota", "credenciamento"),
    [
        (ADERENTE, "nacional", "nacional", "ok"),
        (FORA, "nao_atendida", "municipal_sem_driver", "acao_externa"),
    ],
)
async def test_consulta_capacidades_e_preflight_decidem_com_o_par(
    cliente, tenant, codigo, emissao, rota, credenciamento
) -> None:
    async def ler(caminho: str, **params: str) -> dict:
        resposta = await cliente.get(caminho, params=params, headers=tenant["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        return resposta.json()

    assert (await ler(f"/v1/municipios/{codigo}"))["emissao"] == emissao
    capacidades = await ler("/v2/capacidades", municipio=codigo, ambiente="homologacao")
    assert capacidades["nfse_no_municipio"]["emissao"] == rota
    preflight = await ler(
        "/v2/preflight", modelo="nfse", municipio=codigo, ambiente="homologacao", cnpj=CNPJ
    )
    item = next(i for i in preflight["itens"] if i["item"] == "credenciamento")
    assert item["situacao"] == credenciamento
