"""Rota `POST /v1/tributario/simples/apuracao`: o contrato HTTP da apuração segregada.

Cálculo sem gravação: nada do pedido fica no banco, então não há dado de outro tenant a alcançar. O que se prova aqui
é o exemplo oficial pela rota, a memória com fonte e hash, a recusa com código e motivo, a pendência sem zero e a
credencial obrigatória.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from app.tributario.simples_receita import SUBITENS_SEM_PISO, TipoQualificacao
from app.tributario.simples_schemas import NomeTributo, ParcelaReceitaIn

from tests.test_previa_com_memoria import _fonte_confere

ROTA = "/v1/tributario/simples/apuracao"
ZERO_FOLHA = {
    "pro_labore": "0",
    "decimo_terceiro": "0",
    "cpp_recolhida": "0",
    "fgts_recolhido": "0",
}


def _meses(
    primeiro_ano: int, quantos: int, receita: str, folha: str | None
) -> list[dict[str, Any]]:
    linhas = []
    for i in range(quantos):
        linha: dict[str, Any] = {
            "competencia": f"{primeiro_ano + i // 12}-{i % 12 + 1:02d}",
            "receita_interna": receita,
            "receita_externa": "0",
        }
        if folha is not None:
            linha["folha"] = {"remuneracoes": folha, **ZERO_FOLHA}
        linhas.append(linha)
    return linhas


def _pedido(folha: str | None = "7000.00") -> dict[str, Any]:
    return {
        "competencia": "2026-11",
        "inicio_atividade": "2015-03-02",
        "receita_interna": "150000.00",
        "receita_externa": "0",
        "estabelecimentos": [
            {
                "identificador": "matriz",
                "uf": "SP",
                "municipio": "3509502",
                "parcelas": [
                    {
                        "atividade": "revenda",
                        "receita": "100000.00",
                        "qualificacoes": [{"tributo": "ICMS", "tipo": "substituicao_tributaria"}],
                    },
                    {"atividade": "servico_fator_r", "receita": "50000.00"},
                ],
            }
        ],
        "historico": _meses(2025, 22, "25000.00", folha),
    }


async def test_apuracao_com_memoria_fundamento_e_fontes(cliente, tenant_pronto) -> None:
    resposta = await cliente.post(ROTA, json=_pedido(), headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert corpo["situacao"] == "calculada"
    # revenda sem ICMS: 5.320 x 66% = 3.511,20; serviço no Anexo III: 50.000 x 8,08% = 4.040,00
    assert corpo["valor_devido"] == "7551.20"
    assert corpo["fator_r"] == {
        "folha": "84000.00",
        "receita": "300000.00",
        "fator": "0.280000",
        "anexo": "III",
        "regra": "folha / receita (art. 26, §6º, III, e §7º, III)",
    }
    revenda, servico = corpo["parcelas"]
    icms = next(t for t in revenda["tributos"] if t["tributo"] == "ICMS")
    assert (icms["situacao"], icms["valor"]) == ("fora_do_das", None)
    assert "art. 25, §6º e §8º, I" in icms["fundamento"]
    assert servico["passos"] and servico["anexo"] == "III"
    assert corpo["destinos"] == [
        {"tributo": "ISS", "uf": "SP", "municipio": "3509502", "valor": "1292.80"}
    ]
    assert corpo["receita_por_estabelecimento"] == {"matriz": "150000.00"}
    assert corpo["receitas"][0]["rbt12"] == "300000.00"
    assert corpo["limites"][0]["inicio_efeito"] is None
    assert (corpo["vigencia_inicio"], corpo["vigencia_fim_exclusivo"]) == (
        "2018-01-01",
        "2027-01-01",
    )
    assert corpo["regra_arredondamento"].strip() and corpo["versao_regra"].strip()
    assert len(corpo["fontes"]) >= 6
    for fonte in corpo["fontes"]:
        assert fonte["referencia"].strip()
        _fonte_confere(fonte)


async def test_fontes_de_2027_conferem_com_o_manifesto(cliente, tenant_pronto) -> None:
    pedido = _pedido()
    pedido.update(competencia="2027-02", historico=_meses(2026, 13, "25000.00", "7000.00"))
    resposta = await cliente.post(ROTA, json=pedido, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    assert {t["tributo"] for t in resposta.json()["total_por_tributo"]} >= {"CBS", "IBS"}
    for fonte in resposta.json()["fontes"]:
        _fonte_confere(fonte)


async def test_sem_folha_fica_pendente_com_totais_nulos(cliente, tenant_pronto) -> None:
    resposta = await cliente.post(
        ROTA, json=_pedido(folha=None), headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert (corpo["situacao"], corpo["valor_devido"], corpo["fator_r"]) == ("pendente", None, None)
    assert corpo["pendencias"][0]["codigo"] == "SIMPLES_FOLHA_AUSENTE"
    assert corpo["parcelas"][1]["anexo"] is None


async def test_folha_do_mes_no_inicio_de_atividade(cliente, tenant_pronto) -> None:
    pedido = _pedido()
    pedido.update(
        inicio_atividade="2026-11-03",
        historico=[],
        folha_do_mes={"remuneracoes": "1", **ZERO_FOLHA},
    )
    resposta = await cliente.post(ROTA, json=pedido, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["fator_r"]["anexo"] == "V"


@pytest.mark.parametrize(
    ("mudanca", "codigo", "motivo"),
    [
        ({"receita_interna": "150000.01"}, "PEDIDO_INVALIDO", "SIMPLES_SEGREGACAO_NAO_FECHA"),
        ({"historico": []}, "PEDIDO_INVALIDO", "SIMPLES_HISTORICO_INCOMPLETO"),
        (
            {"competencia": "2017-11"},
            "SIMPLES_SEM_TABELA_VIGENTE",
            "SIMPLES_COMPETENCIA_SEM_TABELA",
        ),
        (
            {"competencia": "2025-11", "historico": _meses(2024, 22, "25000.00", "7000.00")},
            "SIMPLES_NAO_SUPORTADO",
            "SIMPLES_SUBLIMITE_SEM_FONTE",
        ),
    ],
)
async def test_recusa_com_codigo_e_motivo(
    cliente, tenant_pronto, mudanca: dict[str, Any], codigo: str, motivo: str
) -> None:
    resposta = await cliente.post(
        ROTA, json={**_pedido(), **mudanca}, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 422, resposta.text
    corpo = resposta.json()
    assert (corpo["codigo"], corpo["motivo"]) == (codigo, motivo)
    if codigo != "PEDIDO_INVALIDO":
        assert corpo["fonte_faltante"]


@pytest.mark.parametrize("onde", ["pedido", "parcela", "qualificacao"])
async def test_campo_desconhecido_nao_passa_calado(cliente, tenant_pronto, onde: str) -> None:
    pedido = copy.deepcopy(_pedido())
    parcela = pedido["estabelecimentos"][0]["parcelas"][0]
    alvo = {"pedido": pedido, "parcela": parcela, "qualificacao": parcela["qualificacoes"][0]}[onde]
    alvo["isento"] = True
    resposta = await cliente.post(ROTA, json=pedido, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 422, resposta.text


async def test_sem_chave_e_401(cliente) -> None:
    assert (await cliente.post(ROTA, json=_pedido())).status_code == 401


def test_enums_do_contrato_cobrem_as_tabelas() -> None:
    from app.tributario.simples_previa import partilhas, tabelas_lc214
    from app.tributario.simples_receita import QUALIFICACOES

    colunas = {
        c
        for t in (partilhas(), *(x.partilhas for x in tabelas_lc214()))
        for p in t.values()
        for c in p.colunas
    }
    assert colunas == set(NomeTributo.__args__)  # type: ignore[attr-defined]
    assert set(QUALIFICACOES) == set(TipoQualificacao)
    for subitem in SUBITENS_SEM_PISO:
        ParcelaReceitaIn(atividade="servico_anexo_iii", receita="1", subitem_lc116=subitem)
