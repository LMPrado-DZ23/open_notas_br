"""Subitem da lista da LC 116/2003: "7.02" e "07.02" são o mesmo, na rota e no motor.

Os subitens 7.02, 7.05 e 16.01 ficam fora do piso de 2% do ISS (Res. CGSN 140/2018, art. 31, parágrafo único). A
comparação era com o texto como veio: "07.02" perdia a exceção e pagava ISS a mais; "7.01", válido, levava 422.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from app.tributario.simples import SimplesInvalido
from app.tributario.simples_apuracao import ParcelaApurada, apurar
from app.tributario.simples_receita import Qualificacao
from app.tributario.simples_schemas import ParcelaReceitaIn
from pydantic import ValidationError

from tests.simples_comum import apuracao, estabelecimento, parcela, q, serie, valores

ROTA = "/v1/tributario/simples/apuracao"
MESMOS = [("7.02", "07.02"), ("7.05", "07.05")]
INVALIDOS = [
    "0.01",
    "00.01",
    "41.01",
    "99.05",
    "007.02",
    "7.2",
    "16.1",
    "7.00",
    "7.002",
    "7,02",
    " 7.02",
    "7.02\n",
    "\u0667.02",
    "",
]
#: Qualificação do ISS e o ISS esperado em 100.000 (2,5856% sem redução): tudo abaixo do piso, só vale na exceção.
CASOS = [
    (("reducao", "50"), "1292.80"),
    (("reducao", "80"), "517.12"),  # acima de 60%: só nos três subitens
    (("isencao", None), None),
]


def _motor(subitem: str | None, qual: Qualificacao) -> ParcelaApurada:
    receita = parcela("servico_anexo_iii", 100_000, qual, subitem_lc116=subitem)
    return apurar(
        apuracao("2026-11", serie("2026-10", [25_000] * 22), estabelecimento(receita))
    ).parcelas[0]


def _pedido(subitem: str, tipo: str, reducao: str | None) -> dict[str, Any]:
    qual: dict[str, Any] = {"tributo": "ISS", "tipo": tipo}
    if reducao is not None:
        qual["percentual_reducao"] = reducao
    historico = [
        {
            "competencia": f"{2025 + i // 12}-{i % 12 + 1:02d}",
            "receita_interna": "25000.00",
            "receita_externa": "0",
        }
        for i in range(22)
    ]
    receita = {
        "atividade": "servico_anexo_iii",
        "receita": "100000.00",
        "subitem_lc116": subitem,
        "qualificacoes": [qual],
    }
    return {
        "competencia": "2026-11",
        "inicio_atividade": "2015-03-02",
        "receita_interna": "100000.00",
        "receita_externa": "0",
        "estabelecimentos": [
            {"identificador": "matriz", "uf": "SP", "municipio": "3509502", "parcelas": [receita]}
        ],
        "historico": historico,
    }


@pytest.mark.parametrize("subitem", ["7.02", "07.02", "7.05", "07.05", "16.01"])
@pytest.mark.parametrize(("qualificacao", "iss"), CASOS)
def test_motor_a_excecao_do_piso_vale_nas_duas_escritas(
    subitem: str, qualificacao: tuple[str, str | None], iss: str | None
) -> None:
    apurada = _motor(subitem, q("ISS", *qualificacao))
    assert valores(apurada).get("ISS") == iss


@pytest.mark.parametrize("subitem", ["7.02", "07.02", "7.05", "07.05", "16.01"])
@pytest.mark.parametrize(("qualificacao", "iss"), CASOS)
async def test_rota_a_excecao_do_piso_vale_nas_duas_escritas(
    cliente, tenant_pronto, subitem: str, qualificacao: tuple[str, str | None], iss: str | None
) -> None:
    resposta = await cliente.post(
        ROTA, json=_pedido(subitem, *qualificacao), headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    linha = next(t for t in resposta.json()["parcelas"][0]["tributos"] if t["tributo"] == "ISS")
    assert linha["valor"] == iss


@pytest.mark.parametrize("subitem", ["7.01", "07.01", "1.01", "01.01", "17.02", "40.01"])
def test_subitem_valido_fora_da_excecao_passa_e_para_no_piso(subitem: str) -> None:
    ParcelaReceitaIn(atividade="servico_anexo_iii", receita="1", subitem_lc116=subitem)
    assert valores(_motor(subitem, q("ISS", "reducao", "50")))["ISS"] == "2000.00"
    with pytest.raises(SimplesInvalido) as erro:
        _motor(subitem, q("ISS", "isencao"))
    assert erro.value.codigo == "SIMPLES_ISS_SEM_ISENCAO"


@pytest.mark.parametrize("subitem", INVALIDOS)
def test_subitem_invalido_e_recusado_no_esquema_e_no_motor(subitem: str) -> None:
    with pytest.raises(ValidationError):
        ParcelaReceitaIn(atividade="servico_anexo_iii", receita="1", subitem_lc116=subitem)
    with pytest.raises(SimplesInvalido) as erro:
        parcela("servico_anexo_iii", Decimal(1), subitem_lc116=subitem)
    assert erro.value.codigo == "SIMPLES_SUBITEM_INVALIDO"


@pytest.mark.parametrize("onde", ["estabelecimento", "municipio_iss"])
def test_municipio_com_digito_de_outro_alfabeto_e_recusado_no_motor(onde: str) -> None:
    """`isdigit()` aceita dígito árabe-índico, e `int()` o converte: o código passava por quem chama o motor direto."""
    # A UF vai em ASCII: é o resto do código que escapava.
    de_fora = "35" + "09502".translate({ord("0") + i: 0x660 + i for i in range(10)})
    extras = {"municipio_iss": de_fora} if onde == "municipio_iss" else {}
    local = estabelecimento(parcela("servico_anexo_iii", 1_000, **extras))
    if onde == "estabelecimento":
        local = replace(local, municipio=de_fora)
    with pytest.raises(SimplesInvalido) as erro:
        apurar(apuracao("2026-11", serie("2026-10", [25_000] * 22), local))
    assert erro.value.codigo == "SIMPLES_MUNICIPIO_INVALIDO"
