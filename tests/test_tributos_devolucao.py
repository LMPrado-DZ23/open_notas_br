"""Devolução em partes: a soma volta a ser a nota original, a `/v2` aceita cada parte, e o que falta ou não cabe é explicado.

Os limites da conta (1 centavo por item, nenhuma parte negativa) estão em `test_propriedade_partes_da_devolucao.py`.
"""

from __future__ import annotations

import itertools
import socket
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Any

import pytest
from app.api.v1.tributario_devolucao import calcular_devolucao
from app.api.v1.tributario_venda import calcular_venda
from app.contrato_v2.pedido import PedidoV2In, converter
from app.contrato_v2.tributos_devolucao_schemas import TributosDaDevolucaoIn
from app.contrato_v2.tributos_venda_schemas import TributosDaVendaIn
from app.nfe.validacao import validar_xsd
from lxml import etree

from tests.contrato_v2_comum import DESTINATARIO, EMITENTE, cabecalho, referencia
from tests.tributos_devolucao_comum import FORNECEDOR, devolucao, em_partes, nota_v2
from tests.tributos_venda_comum import (
    CUMULATIVO,
    DEZEMBRO,
    FEVEREIRO,
    INTEGRAL,
    MAIO,
    NO_DAS,
    item,
    pedido_v2,
    venda,
)

ROTA = "/v1/tributario/devolucao/calcular"
SIMPLES = ("101", "102", "103", "201", "202", "203", "300", "400", "500", "900")
NORMAL = ("00", "10", "20", "30", "40", "41", "50", "51", "60", "70", "90", "61")
QUARENTA_E_NOVE = {"PIS": "49", "COFINS": "49"}
COMPRA_900 = {"tipo": "compra", "codigos": {**QUARENTA_E_NOVE, "CSOSN": "900"}}


def _original(
    codigo: str,
    *,
    regime: str = "lucro_real",
    quando: date = DEZEMBRO,
    escolhas: dict[str, bool] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """O pedido `/v2` de uma NF-e a contribuinte: 3 unidades de R$ 33,37, com desconto e frete."""
    normal = regime == "lucro_real"
    linha = {
        "qCom_dec": "3.0000",
        "vUnCom_cents": 3_337,
        "vDesc_cents": 101,
        "vFrete_cents": 55,
        **(CUMULATIVO if normal else NO_DAS),
        **({"IBSCBS": INTEGRAL} if normal else {}),
    }
    pedido = venda(
        item(codigo, **(linha | extra)),
        modelo="55",
        regime=regime,
        data_emissao=quando.isoformat(),
        indFinal="0",
        indIEDest="1",
        **({"simples_regime_regular": False} if not normal and quando.year > 2026 else {}),
        **(escolhas or {}),
    )
    pronta = calcular_venda(TributosDaVendaIn(**pedido), tenant=None).model_dump(mode="json")
    assert pronta["situacao"] == "calculado", pronta
    return pedido_v2(pedido, pronta)


def _calcular(pedido: dict[str, Any]) -> dict[str, Any]:
    return calcular_devolucao(TributosDaDevolucaoIn(**pedido), tenant=None).model_dump(mode="json")


def _aceita(pedido: dict[str, Any], resposta: dict[str, Any]) -> None:
    assert resposta["situacao"] == "calculado", resposta
    quem = FORNECEDOR if pedido["indIEDest"] == "1" else DESTINATARIO
    converter(PedidoV2In(**nota_v2(pedido, resposta, quem)), modelo_codigo="55")


def _somas(arvore: Any, onde: str = "") -> dict[str, int]:
    """Todo `_cents` da árvore, pelo caminho."""
    saida: dict[str, int] = {}
    for campo, valor in arvore.items() if isinstance(arvore, dict) else ():
        if isinstance(valor, dict):
            saida |= _somas(valor, f"{onde}{campo}.")
        elif campo.endswith("_cents") and campo != "vUnCom_cents":
            saida[onde + campo] = valor
    return saida


def _em_tres(original: dict[str, Any], **extra: Any) -> list[dict[str, Any]]:
    respostas = []
    for antes, agora in em_partes(original["itens"][0]["qCom_dec"], 3):
        pedido = devolucao(original, antes=[antes], agora=[agora], **extra)
        respostas.append(_calcular(pedido))
        _aceita(pedido, respostas[-1])
    return respostas


def _itens(respostas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r["v2"]["itens"][0] for r in respostas]


def _recusa(pedido: dict[str, Any]) -> dict[str, Any]:
    resposta = _calcular(pedido)
    assert resposta["situacao"] == resposta["itens"][0]["situacao"] == "recusado", resposta
    assert resposta["v2"] is resposta["valor_da_nota_cents"] is resposta["itens"][0]["v2"] is None
    return resposta["itens"][0]["recusas"][0]


# ------------------------------------------------------------------------------ a soma é a nota original


@pytest.mark.parametrize("quando", [DEZEMBRO, MAIO], ids=["2026", "2027"])
@pytest.mark.parametrize(
    ("regime", "codigo"),
    [("simples_nacional", c) for c in SIMPLES] + [("lucro_real", c) for c in NORMAL],
)
def test_tres_devolucoes_de_venda_somam_a_nota(regime, codigo, quando) -> None:
    original = _original(codigo, regime=regime, quando=quando)
    respostas = _em_tres(original, regime=regime)
    for onde, devido in (
        ("itens", _somas(original["itens"][0])),
        ("total", _somas(original["total"])),
    ):
        partes = [
            _somas(r["v2"]["itens"][0] if onde == "itens" else r["v2"]["total"]) for r in respostas
        ]
        assert {k: sum(p.get(k, 0) for p in partes) for k in devido} == devido
        assert all(valor >= 0 for p in partes for valor in p.values())
    total = original["total"]
    assert sum(r["valor_da_nota_cents"] for r in respostas) == total.get(
        "vNFTot_cents", total["vNF_cents"]
    )
    assert {r["v2"]["pag"]["detPag"][0]["tPag"] for r in respostas} == {"90"}


def test_a_parte_que_a_v2_recusava_passa() -> None:
    """3 x R$ 10,00 com PIS de 1,65%: 0,50 na nota, e 16 ou 17 centavos em cada parte."""
    original = _original("41", qCom_dec="3.0000", vUnCom_cents=1_000, vDesc_cents=0, vFrete_cents=0)
    linha = original["itens"][0]
    assert linha["PIS"] == {"CST": "01", "vBC_cents": 3_000, "pPIS_ppm": 16_500, "vPIS_cents": 50}
    partes = [i["PIS"]["vPIS_cents"] for i in _itens(_em_tres(original, regime="lucro_real"))]
    assert sorted(partes) == [16, 17, 17]


def test_a_nota_inteira_de_uma_vez_e_igual_a_original() -> None:
    original = _original("10", quando=MAIO)
    pedido = devolucao(original, regime="lucro_real")
    resposta = _calcular(pedido)
    _aceita(pedido, resposta)
    assert resposta["v2"]["itens"][0] == original["itens"][0] | {"CFOP": "1411"}
    assert resposta["v2"]["total"] == original["total"]
    assert (resposta["v2"]["finNFe"], resposta["v2"]["tpNF"]) == ("4", "0")
    assert resposta["v2"]["NFref"] == [{"refNFe": pedido["chave_original"]}]
    assert resposta["v2"]["infCpl"] is None
    assert resposta["acrescimos"]["soma_cents"] > 0
    assert set(resposta["fora_dos_campos"].values()) == {0}
    assert resposta["v2"]["calculo"]["motor"].endswith("/devolucao-v1")
    assert _calcular(pedido) == resposta
    outra = pedido | {"indFinal": "1"}
    assert _calcular(outra)["v2"]["calculo"]["id"] != resposta["v2"]["calculo"]["id"]


def test_dois_itens_com_quantidades_diferentes() -> None:
    primeiro, segundo = _original("00"), _original("20")
    original = primeiro | {"itens": [primeiro["itens"][0], segundo["itens"][0]]}
    pedido = devolucao(original, regime="lucro_real", agora=["1.5000", "0.0100"], antes=["1", "2"])
    resposta = _calcular(pedido)
    _aceita(pedido, resposta)
    um, dois = resposta["v2"]["itens"]
    assert (um["qCom_dec"], dois["qCom_dec"]) == ("1.5000", "0.0100")
    assert resposta["v2"]["total"]["vProd_cents"] == um["vProd_cents"] + dois["vProd_cents"]


def test_unidade_tributavel_combustivel_e_complementos() -> None:
    """`qTrib` e as quantidades do combustível são partidas; o encerrante, o pedido e a informação da venda ficam nela."""
    original = _original("61")
    linha = original["itens"][0]
    linha |= {"uTrib": "L", "qTrib_dec": "3.0000", "vUnTrib_dec": "33.37", "infAdProd": "da venda"}
    linha |= {"xPed": "77", "vTotTrib_cents": 301}
    linha["comb"] |= {
        "qTemp_dec": "3.0000",
        "vPart_cents": 50,
        "encerrante": {
            "nBico": "1",
            "nTanque": "1",
            "vEncIni_dec": "1.000",
            "vEncFin_dec": "4.000",
        },
    }
    partes = _itens(
        [
            _calcular(devolucao(original, regime="lucro_real", agora=[agora], antes=[antes]))
            for antes, agora in em_partes("3.0000", 3)
        ]
    )
    assert [p["qTrib_dec"] for p in partes] == ["1.0000"] * 3
    assert [p["comb"]["qTemp_dec"] for p in partes] == ["1.0000"] * 3
    assert {p["comb"]["vPart_cents"] for p in partes} == {50}
    assert sum(p["vTotTrib_cents"] for p in partes) == 301
    assert all(not {"infAdProd", "xPed"} & set(p) and "encerrante" not in p["comb"] for p in partes)


def test_nota_original_um_centavo_fora_da_conta_acerta_o_unitario() -> None:
    """Etiqueta de balança: 1,004 x 1,00 cobrado a R$ 0,99. Nas partes que não fecham com o preço, ele é o valor dividido pela
    quantidade."""
    original = _original("41", qCom_dec="1.0040", vUnCom_cents=100, vDesc_cents=0, vFrete_cents=0)
    linha = original["itens"][0]
    linha["vProd_cents"] = 99
    partes = []
    for antes, agora in (("0", "0.9950"), ("0.9950", "0.0090")):
        pedido = devolucao(original, regime="lucro_real", agora=[agora], antes=[antes])
        partes.append(_calcular(pedido))
        _aceita(pedido, partes[-1])
    assert sum(p["v2"]["itens"][0]["vProd_cents"] for p in partes) == 99


def test_unitario_refeito_quando_o_valor_da_nota_nao_e_o_do_preco() -> None:
    original = _original("41", qCom_dec="2.0000", vUnCom_cents=100, vDesc_cents=0, vFrete_cents=0)
    original["itens"][0]["vProd_cents"] = 206
    pedido = devolucao(original, regime="lucro_real", agora=["1"], antes=["0"])
    resposta = _calcular(pedido)
    _aceita(pedido, resposta)
    linha = resposta["v2"]["itens"][0]
    assert (linha["vProd_cents"], linha["vUnCom_dec"]) == (103, "1.0300000000")
    assert "vUnCom_cents" not in linha


def test_desconto_nao_cai_numa_parte_sem_valor() -> None:
    """R$ 0,10 com R$ 0,09 de desconto: a parte de 0,0100 vale zero, e o desconto dela também."""
    original = _original("41", qCom_dec="1.0000", vUnCom_cents=10, vDesc_cents=9, vFrete_cents=0)
    pedido = devolucao(original, regime="lucro_real", antes=["0.1050"], agora=["0.0100"])
    linha = _calcular(pedido)["v2"]["itens"][0]
    assert (linha["vProd_cents"], linha["vDesc_cents"]) == (0, 0)


def test_fcp_da_substituicao_entra_no_dinheiro_e_nao_no_total() -> None:
    original = _original("10")
    st = original["itens"][0]["ICMS"]
    st |= {"vBCFCPST_cents": st["vBCST_cents"], "pFCPST_ppm": 20_000, "vFCPST_cents": 250}
    resposta = _calcular(devolucao(original, **COMPRA_900))
    por_fora = st["vICMSST_cents"] + 250
    assert resposta["valor_a_devolver_cents"] - resposta["valor_da_nota_cents"] == por_fora


def test_desconto_de_cem_por_cento_nunca_passa_do_valor_da_parte() -> None:
    original = _original("41", vUnCom_cents=3_337, vFrete_cents=0)
    linha = original["itens"][0]
    linha["vDesc_cents"] = linha["vProd_cents"] - 1
    for resposta in _itens(
        [
            _calcular(devolucao(original, regime="lucro_real", agora=[q], antes=[a]))
            for a, q in em_partes("3.0000", 7)
        ]
    ):
        assert 0 <= resposta["vDesc_cents"] <= resposta["vProd_cents"]


# ------------------------------------------------------------------------------------- quantidade


def _em_fracoes(original: dict[str, Any], n: int, **extra: Any) -> list[dict[str, Any]]:
    """Devolve a nota em `n` partes iguais, com a quantidade exata."""
    total = Fraction(original["itens"][0]["qCom_dec"])
    respostas = []
    for k in range(n):
        antes, agora = total * k / n, total / n
        quantidades = {
            "ja_devolvida_dec": None,
            "devolvida_dec": None,
            "ja_devolvida_fracao": {
                "numerador": antes.numerator,
                "denominador": antes.denominator,
            },
            "devolvida_fracao": {"numerador": agora.numerator, "denominador": agora.denominator},
        }
        pedido = devolucao(original, itens=quantidades, **extra)
        respostas.append(_calcular(pedido))
        _aceita(pedido, respostas[-1])
    return respostas


@pytest.mark.parametrize("n", [3, 7, 12])
@pytest.mark.parametrize("preco", [2_900, 129_997])
def test_caixa_devolvida_em_unidades(n, preco) -> None:
    """1/12 de caixa não cabe em 4 casas: o dinheiro sai da fração exata, e a quantidade da nota fecha na última."""
    original = _original("00", qCom_dec="1.0000", vUnCom_cents=preco, vDesc_cents=0, vFrete_cents=0)
    linha = original["itens"][0]
    linha |= {"uCom": "CX", "uTrib": "UN", "qTrib_dec": f"{n}.0000"}
    linha["vUnTrib_dec"] = f"{Fraction(preco, n * 100):.10f}"
    respostas = _em_fracoes(original, n, regime="lucro_real")
    itens = _itens(respostas)
    assert {i["qTrib_dec"] for i in itens} == {"1.0000"}
    acumulado = [Decimal(0), *itertools.accumulate(Decimal(i["qCom_dec"]) for i in itens)]
    assert acumulado[1:] == [Decimal(10_000 * k // n).scaleb(-4) for k in range(1, n + 1)]
    esperado = [preco * (k + 1) // n - preco * k // n for k in range(n)]
    assert [i["vProd_cents"] for i in itens] == esperado
    assert [r["valor_a_devolver_cents"] for r in respostas] == esperado
    for campo in ("vBC_cents", "vICMS_cents", "vFCP_cents"):
        assert sum(i["ICMS"][campo] for i in itens) == linha["ICMS"][campo]


def test_o_acumulado_arredonda_para_baixo() -> None:
    original = _original("41", qCom_dec="1.0000", vUnCom_cents=2_900, vDesc_cents=0, vFrete_cents=0)
    respostas = _em_fracoes(original, 3, regime="lucro_real")
    assert [r["valor_a_devolver_cents"] for r in respostas] == [966, 967, 967]


def test_fracao_recusada() -> None:
    original = _original("102", regime="simples_nacional", qCom_dec="1.0000")
    pedido = devolucao(original)
    item = pedido["itens"][0]
    with pytest.raises(ValueError, match="um dos dois"):
        TributosDaDevolucaoIn(
            **(
                pedido
                | {"itens": [item | {"devolvida_fracao": {"numerador": 1, "denominador": 2}}]}
            )
        )
    del item["devolvida_dec"]
    item["devolvida_fracao"] = {"numerador": 1, "denominador": 30_000}
    recusa = _recusa(pedido)
    assert (recusa["campo"], recusa["recebido"]) == ("itens[1].devolvida_fracao", "1/30000")
    assert "4 casas" in recusa["regra"]
    item |= {"ja_devolvida_dec": "0.5", "devolvida_fracao": {"numerador": 2, "denominador": 3}}
    assert _recusa(pedido)["esperado"] == "maior que 0 e até 0.5"


@pytest.mark.parametrize(
    ("antes", "agora", "resta"), [("0", "3.0001", "3"), ("2", "1.5", "1"), ("3", "1", "0"), ("4", "1", "0"), ("0", "0", "3")]
)  # fmt: skip
def test_devolver_mais_que_a_nota_e_recusado(antes, agora, resta) -> None:
    recusa = _recusa(
        devolucao(_original("102", regime="simples_nacional"), antes=[antes], agora=[agora])
    )
    assert recusa["campo"] == "itens[1].devolvida_dec"
    assert float(recusa["recebido"]) == float(agora)
    assert float(recusa["esperado"].split()[-1]) == float(resta)


def test_o_que_ja_voltou_e_obrigatorio() -> None:
    pedido = devolucao(_original("102", regime="simples_nacional"))
    del pedido["itens"][0]["ja_devolvida_dec"]
    with pytest.raises(ValueError, match="ja_devolvida_dec"):
        TributosDaDevolucaoIn(**pedido)


# ------------------------------------------------------------------------------ compra, no Simples


def _compra(codigo: str = "10", quando: date = DEZEMBRO, **extra: Any) -> dict[str, Any]:
    return devolucao(_original(codigo, quando=quando), **(COMPRA_900 | extra))


def test_simples_devolve_compra_sem_valor_e_com_o_texto_do_art_59() -> None:
    pedido = _compra()
    resposta = _calcular(pedido)
    _aceita(pedido, resposta)
    linha = resposta["v2"]["itens"][0]
    original = pedido["itens"][0]["original"]["ICMS"]
    assert linha["ICMS"] == {"orig": "0", "CSOSN": "900"}
    assert linha["PIS"] == {"CST": "49", "vBC_cents": 0, "pPIS_ppm": 0, "vPIS_cents": 0}
    fora = resposta["fora_dos_campos"]
    for campo in ("vBC_cents", "vICMS_cents", "vBCST_cents", "vICMSST_cents"):
        assert fora[campo] == original[campo] > 0
    texto = resposta["v2"]["infCpl"]
    assert texto.startswith(
        f"Devolução referente à NF-e 321, série 1, chave {pedido['chave_original']}: "
    )
    assert "base de cálculo do ICMS R$ 99,65; ICMS R$ 11,96;" in texto
    assert resposta["v2"]["tpNF"] == "1"
    avisos = {a["codigo"]: a for a in resposta["avisos"]}
    assert avisos["ICMS_SO_NO_TEXTO"]["fonte"] == "Resolução CGSN 140/2018, art. 59, § 7º"
    assert "TOTAL_MENOR_QUE_O_DA_ORIGINAL" in avisos
    assert resposta["valor_da_nota_cents"] == 10_011 - 101 + 55
    assert (
        resposta["valor_a_devolver_cents"]
        == 10_011 - 101 + 55 + fora["vICMSST_cents"] + fora["vFCPST_cents"]
    )


def test_simples_leva_o_icms_nos_campos_quando_a_loja_escolhe() -> None:
    respostas = _em_tres(_original("10"), **COMPRA_900, destacar_icms=True)
    icms = _original("10")["itens"][0]["ICMS"]
    grupos = [i["ICMS"] for i in _itens(respostas)]
    for campo in ("vBC_cents", "vICMS_cents", "vBCST_cents", "vICMSST_cents"):
        assert sum(g[campo] for g in grupos) == icms[campo]
    assert {g["pICMS_ppm"] for g in grupos} == {120_000}
    assert {r["v2"]["infCpl"] for r in respostas} == {None}
    assert sum(r["valor_da_nota_cents"] for r in respostas) == _original("10")["total"]["vNF_cents"]
    assert all("ICMS_SO_NO_TEXTO" not in {a["codigo"] for a in r["avisos"]} for r in respostas)


def test_destacar_o_icms_e_so_do_csosn_900() -> None:
    pedido = _compra(destacar_icms=True, codigos={**QUARENTA_E_NOVE, "CSOSN": "102"})
    assert _recusa(pedido)["campo"] == "itens[1].codigos.CSOSN"


def test_o_fcp_proprio_nao_cabe_no_csosn_900_e_vai_ao_texto() -> None:
    resposta = _calcular(_compra("00", destacar_icms=True))
    assert resposta["v2"]["itens"][0]["ICMS"]["vICMS_cents"] > 0
    assert resposta["fora_dos_campos"]["vFCP_cents"] > 0
    assert resposta["fora_dos_campos"]["vICMS_cents"] == 0
    assert "FCP R$" in resposta["v2"]["infCpl"]


def test_compra_de_outro_simples_tambem_pede_escolha_para_os_valores() -> None:
    original = _original("101", regime="simples_nacional")
    pedido = devolucao(original, tipo="compra", codigos={**QUARENTA_E_NOVE, "CSOSN": "102"})
    resposta = _calcular(pedido)
    _aceita(pedido, resposta)
    assert resposta["v2"]["itens"][0]["ICMS"] == {"orig": "0", "CSOSN": "102"}
    assert resposta["v2"]["infCpl"] is None  # crédito do Simples não é imposto destacado


def test_mei_devolve_venda_e_compra_com_900() -> None:
    original = _original("102", regime="mei", quando=FEVEREIRO)
    pedido = devolucao(original, regime="mei", codigos={"CSOSN": "900"})
    _aceita(pedido, _calcular(pedido))
    sem_codigo = _recusa(devolucao(original, regime="mei"))
    assert "337" in sem_codigo["regra"]
    compra = _compra("00", regime="mei")
    _aceita(compra, _calcular(compra))


# ------------------------------------------------------------------------------------- códigos


def test_codigo_do_fornecedor_nao_serve_e_o_item_fica_pendente() -> None:
    resposta = _calcular(_compra(codigos={}))
    assert resposta["situacao"] == "pendente"
    assert resposta["v2"] is None
    pendencias = {p["campo"]: p for p in resposta["itens"][0]["pendencias"]}
    assert set(pendencias) == {f"itens[1].codigos.{c}" for c in ("CSOSN", "PIS", "COFINS")}
    assert all(p["motivo"] == "CAMPO_NAO_INFORMADO" for p in pendencias.values())
    assert "contador" in pendencias["itens[1].codigos.PIS"]["detalhe"]


def test_lucro_real_devolve_compra_do_simples_com_cst() -> None:
    original = _original("101", regime="simples_nacional")
    falta = _calcular(
        devolucao(original, tipo="compra", regime="lucro_real", codigos=QUARENTA_E_NOVE)
    )
    assert [p["campo"] for p in falta["itens"][0]["pendencias"]] == ["itens[1].codigos.CST"]
    pedido = devolucao(
        original, tipo="compra", regime="lucro_real", codigos={**QUARENTA_E_NOVE, "CST": "90"}
    )
    resposta = _calcular(pedido)
    _aceita(pedido, resposta)
    assert resposta["v2"]["itens"][0]["ICMS"] == {"orig": "0", "CST": "90"}


def test_lucro_real_leva_icms_e_escolhe_pis_e_cofins() -> None:
    original = _original("00")
    extra = {"tipo": "compra", "regime": "lucro_real", "codigos": QUARENTA_E_NOVE}
    sem = _itens(_em_tres(original, **extra))
    com = _em_tres(original, **extra, destacar_pis_cofins=True)
    linha = original["itens"][0]
    for grupos in (sem, _itens(com)):
        assert sum(i["ICMS"]["vICMS_cents"] for i in grupos) == linha["ICMS"]["vICMS_cents"]
    assert {i["PIS"]["vPIS_cents"] for i in sem} == {0}
    for tributo in ("PIS", "COFINS"):
        valores = [i[tributo] for i in _itens(com)]
        assert sum(v[f"v{tributo}_cents"] for v in valores) == linha[tributo][f"v{tributo}_cents"]
        assert {v["CST"] for v in valores} == {"49"}


def test_cst_sem_valor_tira_o_pis_da_nota_e_diz_quanto() -> None:
    original = _original("00")
    pedido = devolucao(original, regime="lucro_real", codigos={"PIS": "08", "COFINS": "08"})
    resposta = _calcular(pedido)
    _aceita(pedido, resposta)
    assert resposta["v2"]["itens"][0]["PIS"] == {"CST": "08"}
    assert resposta["fora_dos_campos"]["vPIS_cents"] == original["itens"][0]["PIS"]["vPIS_cents"]
    assert resposta["v2"]["infCpl"] is None
    assert "CODIGOS_DA_NOTA_ORIGINAL" not in {a["codigo"] for a in resposta["avisos"]}
    sem_codigo = _calcular(devolucao(original, regime="lucro_real"))
    assert "CODIGOS_DA_NOTA_ORIGINAL" in {a["codigo"] for a in sem_codigo["avisos"]}


def test_pis_e_cofins_por_substituicao_acompanham_a_nota() -> None:
    original = _original("41")
    linha = original["itens"][0]
    linha["PISST"] = {"vBC_cents": 1_000, "pPIS_ppm": 16_500, "vPIS_cents": 16}
    linha["COFINSST"] = {"vBC_cents": 1_000, "pCOFINS_ppm": 76_000, "vCOFINS_cents": 76}
    partes = _itens(_em_tres(original, regime="lucro_real"))
    assert sum(p["PISST"]["vPIS_cents"] for p in partes) == 16
    compra = _calcular(devolucao(original, **COMPRA_900))
    assert "PISST" not in compra["v2"]["itens"][0]
    fora = compra["fora_dos_campos"]
    assert (fora["vPISST_cents"], fora["vCOFINSST_cents"]) == (16, 76)
    assert fora["vCOFINS_cents"] == linha["COFINS"]["vCOFINS_cents"]


@pytest.mark.parametrize(
    ("codigos", "campo"),
    [({"CSOSN": "900", "CST": "90"}, "itens[1].codigos"), ({"CST": "99"}, "itens[1].codigos.CST")],
)
def test_codigo_dobrado_ou_fora_da_tabela(codigos, campo) -> None:
    assert (
        _recusa(devolucao(_original("00"), regime="lucro_real", codigos=codigos))["campo"] == campo
    )


def test_desonerado_que_saiu_do_preco_nao_troca_de_codigo() -> None:
    original = _original(
        "40",
        ICMS={
            "orig": "0",
            "CST": "40",
            "vICMSDeson_cents": 100,
            "motDesICMS": "9",
            "indDeduzDeson": "1",
        },
        escolhas={"excluir_desonerado_pis_cofins": True, "excluir_desonerado_ibs_cbs": True},
    )
    mesma = _em_tres(original, regime="lucro_real")
    assert sum(i["ICMS"]["vICMSDeson_cents"] for i in _itens(mesma)) == 100
    pedido = devolucao(original, regime="lucro_real", codigos={"CST": "00"})
    assert "desonerado" in _recusa(pedido)["regra"]


def test_cfop_que_nao_e_de_devolucao_ou_do_outro_sentido() -> None:
    original = _original("102", regime="simples_nacional")
    assert "327" in _recusa(devolucao(original, itens={"CFOP": "1102"}))["regra"]
    assert "519" in _recusa(devolucao(original, itens={"CFOP": "5202"}))["regra"]


# ------------------------------------------------------------------------------------- IPI


def _com_ipi(**extra: Any) -> dict[str, Any]:
    return _original(
        "00",
        CFOP="5101",
        IPI={"CST": "50", "cEnq": "999", "pIPI_ppm": 100_000, "vBC_cents": 9_965},
        **extra,
    )


def test_ipi_vai_em_imposto_devolvido_com_o_percentual() -> None:
    original = _com_ipi()
    respostas = _em_tres(original, **COMPRA_900)
    grupos = [i["impostoDevol"] for i in _itens(respostas)]
    assert [g["pDevol_ppm"] for g in grupos] == [333_300] * 3
    assert (
        sum(g["IPI"]["vIPIDevol_cents"] for g in grupos)
        == original["itens"][0]["IPI"]["vIPI_cents"]
    )
    assert all("IPI" not in i for i in _itens(respostas))
    assert sum(r["valor_da_nota_cents"] for r in respostas) == original["total"]["vNF_cents"]


def test_ipi_no_grupo_proprio_com_o_codigo_da_loja() -> None:
    original = _com_ipi()
    codigos = {**QUARENTA_E_NOVE, "IPI": "99"}
    respostas = _em_tres(original, tipo="compra", regime="lucro_real", codigos=codigos)
    grupos = [i["IPI"] for i in _itens(respostas)]
    assert {g["CST"] for g in grupos} == {"99"}
    assert sum(g["vIPI_cents"] for g in grupos) == original["itens"][0]["IPI"]["vIPI_cents"]
    assert all("impostoDevol" not in i for i in _itens(respostas))


def test_ipi_sem_valor_nao_gera_grupo_e_codigo_sem_ipi_e_recusado() -> None:
    original = _original("00", CFOP="5101", IPI={"CST": "53", "cEnq": "999"})
    linha = _calcular(devolucao(original, **COMPRA_900))["v2"]["itens"][0]
    assert not {"IPI", "impostoDevol"} & set(linha)
    recusa = _recusa(devolucao(_original("00"), regime="lucro_real", codigos={"IPI": "99"}))
    assert recusa["campo"] == "itens[1].codigos.IPI"


# ------------------------------------------------------------------------------------- IBS e CBS


def test_nota_de_2026_devolvida_em_2027_sai_sem_ibs_e_cbs() -> None:
    respostas = _em_tres(_original("00"), regime="lucro_real", data_emissao=MAIO.isoformat())
    assert all("IBSCBS" not in i and "vItem_cents" not in i for i in _itens(respostas))
    assert "UB12-10" in next(
        a["fonte"] for a in respostas[0]["avisos"] if a["codigo"] == "IBS_CBS_DE_TESTE_FORA"
    )
    assert sum(r["valor_da_nota_cents"] for r in respostas) == _original("00")["total"]["vNF_cents"]


def test_nota_de_antes_da_incidencia_leva_so_a_classificacao() -> None:
    original = _original("00", quando=FEVEREIRO)
    respostas = _em_tres(original, regime="lucro_real", data_emissao=MAIO.isoformat())
    assert [i["IBSCBS"] for i in _itens(respostas)] == [INTEGRAL] * 3
    assert "IBS_CBS_SEM_INCIDENCIA_NA_ORIGEM" in {a["codigo"] for a in respostas[0]["avisos"]}
    assert sum(r["valor_da_nota_cents"] for r in respostas) == original["total"]["vNF_cents"]


def test_simples_sem_opcao_nao_leva_o_ibs_e_a_cbs_do_fornecedor() -> None:
    original = _original("00", quando=MAIO, PIS=None, COFINS=None)
    g = original["itens"][0]["IBSCBS"]["gIBSCBS"]
    resposta = _calcular(devolucao(original, **COMPRA_900))
    assert resposta["v2"]["itens"][0]["IBSCBS"] == INTEGRAL
    assert resposta["v2"]["emitente"] == {"crt": "1"}
    fora = resposta["fora_dos_campos"]
    assert (fora["vIBS_cents"], fora["vCBS_cents"]) == (g["vIBS_cents"], g["gCBS"]["vCBS_cents"])
    assert "CBS R$" in resposta["v2"]["infCpl"]
    avisos = {a["codigo"]: a for a in resposta["avisos"]}
    assert avisos["IBS_CBS_DO_FORNECEDOR_FORA"]["fonte"].startswith("sem fonte oficial")
    assert "TOTAL_MENOR_QUE_O_DA_ORIGINAL" in avisos
    pedido = devolucao(original, **COMPRA_900, simples_regime_regular=True)
    optante = _calcular(pedido)
    _aceita(pedido, optante)
    assert optante["v2"]["emitente"] == {"crt": "1", "tpRegimeIBSCBS": "1"}
    assert optante["v2"]["itens"][0]["IBSCBS"]["gIBSCBS"] == g


def test_classificacao_sem_valor_segue_sem_aviso() -> None:
    original = _original("00", quando=MAIO, PIS=None, COFINS=None)
    original["itens"][0]["IBSCBS"] = {"CST": "410", "cClassTrib": "410003"}
    resposta = _calcular(devolucao(original, **COMPRA_900))
    assert "IBS_CBS_DO_FORNECEDOR_FORA" not in {a["codigo"] for a in resposta["avisos"]}


@pytest.mark.parametrize("onde", ["item", "gIBSCBS"])
def test_grupo_do_ibs_e_da_cbs_que_a_rota_nao_devolve(onde) -> None:
    original = _original("00", quando=MAIO)
    grupo = original["itens"][0]["IBSCBS"]
    if onde == "item":
        grupo["gEstornoCred"] = {"vIBSEstCred_cents": 1, "vCBSEstCred_cents": 1}
    else:
        grupo["gIBSCBS"]["gTribCompraGov"] = {
            f"{campo}_{unidade}": 0
            for ente in ("IBSUF", "IBSMun", "CBS")
            for campo, unidade in ((f"pAliq{ente}", "ppm"), (f"vTrib{ente}", "cents"))
        }
    assert _recusa(devolucao(original, regime="lucro_real"))["campo"] == "itens[1].original.IBSCBS"


#: R$ 100,11 de diesel com o IBS por alíquota e a CBS por litro, mais a retenção.
MONO = {
    "gIBSMonoAdValorem": {
        "gMonoPadrao": {
            "vBCMono_cents": 10_011, "pAliqMonoUF_ppm": 5_000, "vIBSMonoUF_cents": 50, "pAliqMonoMun_ppm": 5_000,
            "vIBSMonoMun_cents": 50, "vIBSMono_cents": 100,
        },
        "gMonoReten": {"vBCMonoReten_cents": 1_001, "pAliqMonoReten_ppm": 10_000, "vIBSMonoReten_cents": 10},
    },
    "gCBSMonoAdRem": {
        "gMonoPadrao": {"qBCMono_dec": "10.0000", "adRemCBS_dec": "0.2030", "vCBSMono_cents": 203},
        "gMonoReten": {"qBCMonoReten_dec": "1.0000", "adRemCBSReten_dec": "0.2500", "vCBSMonoReten_cents": 25},
    },
    "vTotIBSMonoItem_cents": 110,
    "vTotCBSMonoItem_cents": 228,
}  # fmt: skip


def test_combustivel_com_ibs_e_cbs_monofasicos() -> None:
    grupo = {"CST": "620", "cClassTrib": "620002", "gIBSCBSMono": MONO}
    original = _original("61", quando=MAIO, PIS=None, COFINS=None)
    original["itens"][0]["IBSCBS"] = grupo
    partes = []
    for antes, agora in em_partes("3.0000", 7):
        pedido = devolucao(original, regime="lucro_real", antes=[antes], agora=[agora])
        resposta = _calcular(pedido)
        assert resposta["situacao"] == "calculado", resposta
        partes.append(resposta["v2"]["itens"][0]["IBSCBS"]["gIBSCBSMono"])
    devido = _somas(MONO)
    somas = [_somas(p) for p in partes]
    assert {campo: sum(s[campo] for s in somas) for campo in devido} == devido
    for parte in partes:
        cbs = parte["gCBSMonoAdRem"]
        juntos = cbs["gMonoPadrao"]["vCBSMono_cents"] + cbs["gMonoReten"]["vCBSMonoReten_cents"]
        assert parte["vTotCBSMonoItem_cents"] == juntos
    compra = _calcular(devolucao(original, tipo="compra", codigos={}))
    assert compra["fora_dos_campos"]["vCBS_cents"] == 228


# ------------------------------------------------------------------------------------- o que não entra


def test_servico_importacao_e_item_incompleto() -> None:
    original = _original("102", regime="simples_nacional")
    linha = original["itens"][0]
    linha["II"] = {"vBC_cents": 1, "vDespAdu_cents": 0, "vII_cents": 0, "vIOF_cents": 0}
    assert _recusa(devolucao(original))["campo"] == "itens[1].original.II"
    del linha["II"]
    preco = linha.pop("vUnCom_cents")
    assert _recusa(devolucao(original))["campo"] == "itens[1].original.vUnCom"
    linha["vUnCom_cents"] = preco
    del linha["ICMS"]
    pendente = _calcular(devolucao(original))
    assert [p["campo"] for p in pendente["itens"][0]["pendencias"]] == ["itens[1].original.ICMS"]


def test_nota_sem_pis_desde_a_extincao() -> None:
    original = _original("102", regime="simples_nacional", quando=MAIO, PIS=None, COFINS=None)
    pedido = devolucao(original, **COMPRA_900)
    resposta = _calcular(pedido)
    _aceita(pedido, resposta)
    assert not {"PIS", "COFINS"} & set(resposta["v2"]["itens"][0])


def test_difal_da_venda_interestadual_volta_inteiro() -> None:
    from tests import nfe_conteudo_comum as c

    original = c.interestadual_difal()
    pedido = devolucao(original, regime="lucro_real", codigos={})
    partes = []
    for antes, agora in em_partes(original["itens"][0]["qCom_dec"], 3):
        pedido["itens"][0] |= {"ja_devolvida_dec": antes, "devolvida_dec": agora}
        resposta = _calcular(pedido)
        assert resposta["situacao"] == "calculado", resposta
        partes.append(resposta["v2"]["itens"][0]["ICMSUFDest"])
    devido = original["itens"][0]["ICMSUFDest"]
    for campo in (k for k in devido if k.endswith("_cents")):
        assert sum(p[campo] for p in partes) == devido[campo]


def test_sem_rede(monkeypatch) -> None:
    pedido = devolucao(_original("00"), regime="lucro_real")

    def proibida(*_: object, **__: object) -> None:
        raise AssertionError("a devolução não usa a rede")

    monkeypatch.setattr(socket.socket, "connect", proibida)
    assert _calcular(pedido)["situacao"] == "calculado"


# ------------------------------------------------------------------------------------- a rota


async def test_chave_com_digito_errado_e_falta_de_credencial(cliente, tenant_pronto) -> None:
    pedido = devolucao(_original("102", regime="simples_nacional"))
    chave = pedido["chave_original"]
    pedido["chave_original"] = chave[:-1] + str((int(chave[-1]) + 1) % 10)
    r = await cliente.post(ROTA, headers=tenant_pronto["cabecalho"], json=pedido)
    assert (r.status_code, r.json()["codigo"], r.json()["motivo"]) == (
        422,
        "PEDIDO_INVALIDO",
        "CHAVE_INVALIDA",
    )
    assert (await cliente.post(ROTA, json=pedido)).status_code == 401


NS = "{http://www.portalfiscal.inf.br/nfe}"


async def _emitir(cliente, tenant_pronto, corpo: dict[str, Any]) -> etree._Element:
    """Autorizada no simulador e válida no XSD."""
    corpo |= {"referencia": referencia()}
    chamador = tenant_pronto["cabecalho"]
    r = await cliente.post("/v2/nfe/documentos", headers=cabecalho(chamador, corpo), json=corpo)
    assert r.status_code == 201, r.text
    assert r.json()["estado"] == "autorizado", r.text
    xml = await cliente.get(f"/v2/nfe/documentos/{corpo['referencia']}/xml", headers=chamador)
    raiz = etree.fromstring(xml.content)
    nfe = raiz if raiz.tag == f"{NS}NFe" else raiz.find(f".//{NS}NFe")
    validar_xsd(etree.tostring(nfe))
    return nfe


@pytest.mark.parametrize("quando", [DEZEMBRO, MAIO], ids=["2026", "2027"])
@pytest.mark.parametrize("tipo", ["venda", "compra"])
async def test_emitida_no_simulador_e_valida_no_xsd(cliente, tenant_pronto, tipo, quando) -> None:
    original = _original("10", quando=quando, CFOP="5401")
    extra = COMPRA_900 if tipo == "compra" else {"regime": "lucro_real", "itens": {"CFOP": "1410"}}
    for antes, agora in em_partes("3.0000", 2):
        pedido = devolucao(
            original, antes=[antes], agora=[agora], **{"itens": {"CFOP": "5411"}, **extra}
        )
        r = await cliente.post(ROTA, headers=tenant_pronto["cabecalho"], json=pedido)
        assert r.status_code == 200, r.text
        nfe = await _emitir(cliente, tenant_pronto, nota_v2(pedido, r.json(), FORNECEDOR))
        assert nfe.findtext(f".//{NS}finNFe") == "4"
        assert nfe.findtext(f".//{NS}emit/{NS}CRT") == ("1" if tipo == "compra" else "3")
        assert nfe.findtext(f".//{NS}refNFe") == pedido["chave_original"]
        assert EMITENTE["cnpj"] in etree.tostring(nfe).decode()


DA_PROPRIA_LOJA = DESTINATARIO | {"documento": EMITENTE["cnpj"], "nome": "Loja Ficticia Ltda"}


@pytest.mark.parametrize("quando", [DEZEMBRO, MAIO], ids=["2026", "2027"])
@pytest.mark.parametrize("quem", [DESTINATARIO, DA_PROPRIA_LOJA], ids=["cpf", "sem-cpf"])
async def test_cupom_devolvido_por_nota_de_entrada(cliente, tenant_pronto, quem, quando) -> None:
    """NFC-e de referência (BA02 aceita o modelo 65). Sem CPF, a 55 ainda exige destinatário (E01-20, 719), e a regra que
    veda o CNPJ do próprio emitente é só da NFC-e (E02-20, 220)."""
    contribuicoes = NO_DAS if quando.year == 2026 else {"PIS": None, "COFINS": None}
    extra = {} if quando.year == 2026 else {"simples_regime_regular": False}
    pedido_da_venda = venda(
        item("102", qCom_dec="3.0000", vUnCom_cents=3_337, **contribuicoes),
        data_emissao=quando.isoformat(),
        **extra,
    )
    pronta = calcular_venda(TributosDaVendaIn(**pedido_da_venda), tenant=None).model_dump(
        mode="json"
    )
    original = pedido_v2(pedido_da_venda, pronta)
    for antes, agora in em_partes("3.0000", 2):
        pedido = devolucao(original, antes=[antes], agora=[agora], modelo="65")
        r = await cliente.post(ROTA, headers=tenant_pronto["cabecalho"], json=pedido)
        assert r.json()["situacao"] == "calculado", r.text
        nfe = await _emitir(cliente, tenant_pronto, nota_v2(pedido, r.json(), quem))
        assert nfe.findtext(f".//{NS}refNFe")[20:22] == "65"
        assert nfe.findtext(f".//{NS}ide/{NS}mod") == "55"
        assert nfe.findtext(f".//{NS}ide/{NS}indFinal") == "1"


def test_texto_da_compra_feita_com_cupom() -> None:
    texto = _calcular(devolucao(_original("00"), **COMPRA_900, modelo="65"))["v2"]["infCpl"]
    assert texto.startswith("Devolução referente à NFC-e 321")
