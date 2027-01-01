"""Tributos da venda inteira: contas conferidas por outro cálculo, pendência, recusa, datas e notas que não são venda.

A conferência dos valores não usa nenhuma função do motor: `_arredonda` faz a NBR 5891 com inteiros. O pedido da `/v2` é o
montado por `tests.tributos_venda_comum.pedido_v2`, e quem o aceita é o conversor da emissão.
"""

from __future__ import annotations

import random
import socket
from datetime import date
from fractions import Fraction
from typing import Any

import pytest
from app.api.v1.tributario_venda import calcular_venda
from app.contrato_v2.pedido import PedidoV2In, converter
from app.contrato_v2.tributos_venda import ratear
from app.contrato_v2.tributos_venda_campos import CAMPOS_DO_ICMS
from app.contrato_v2.tributos_venda_schemas import TributosDaVendaIn
from app.core.catalogo_erros import ErroDeCliente
from app.rtc.tabelas import _dados as tabela_de_classificacao

from tests.contrato_v2_comum import DESTINATARIO
from tests.test_tributos_venda_tabela import NS, ROTA, calcular, emitir
from tests.tributos_venda_comum import (
    CUMULATIVO,
    DEZEMBRO,
    FEVEREIRO,
    INTEGRAL,
    MAIO,
    RETIDO,
    ST,
    icms,
    item,
    pedido_v2,
    venda,
)

ISSQN = {
    "vAliq_ppm": 50_000,
    "cMunFG": "5208707",
    "cListServ": "14.01",
    "indISS": "1",
    "indIncentivo": "2",
}
SEM_CONTRIBUICAO = {"PIS": None, "COFINS": None}
DE_FORA = {
    **DESTINATARIO,
    "uf": "SP",
    "municipio": "Sao Paulo",
    "codigo_municipio": "3550308",
    "cep": "01001000",
}


def _calcular(pedido: dict[str, Any]) -> dict[str, Any]:
    return calcular_venda(TributosDaVendaIn(**pedido), tenant=None).model_dump(mode="json")


def _aceita(pedido: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """Calcula, monta o pedido da `/v2` sem retoque e passa pelo conversor da emissão."""
    resposta = _calcular(pedido)
    assert resposta["situacao"] == "calculado", (resposta["pendencias"], resposta["itens"])
    converter(PedidoV2In(**pedido_v2(pedido, resposta, **extra)), modelo_codigo=pedido["modelo"])
    return resposta


def _pendencias(pedido: dict[str, Any]) -> dict[str, str]:
    resposta = _calcular(pedido)
    assert resposta["situacao"] == "pendente", resposta
    assert resposta["v2"] is resposta["total_a_pagar_cents"] is resposta["acrescimos"] is None
    todas = resposta["pendencias"] + [p for i in resposta["itens"] for p in i["pendencias"]]
    assert all(p["detalhe"].endswith((".", "ICMS.")) and len(p["detalhe"]) > 30 for p in todas)
    return {p["campo"]: p["motivo"] for p in todas}


def _recusas(pedido: dict[str, Any]) -> dict[str, str]:
    resposta = _calcular(pedido)
    assert resposta["situacao"] == "recusado", resposta
    assert resposta["v2"] is None
    return {r["campo"]: r["regra"] for i in resposta["itens"] for r in i["recusas"]}


def _motivo(pedido: dict[str, Any]) -> str:
    with pytest.raises(ErroDeCliente) as exc:
        _calcular(pedido)
    return exc.value.extras["motivo"]


def _real(*itens: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return venda(*itens, **({"regime": "lucro_real"} | extra))


def _do_real(codigo: str = "00", **extra: Any) -> dict[str, Any]:
    return item(codigo, **({**CUMULATIVO, "IBSCBS": INTEGRAL} | extra))


# ------------------------------------------------------------------ conferência independente


def _arredonda(valor: Fraction) -> int:
    """NBR 5891 com inteiros: o meio exato vai ao par."""
    inteiro, resto = divmod(valor.numerator, valor.denominator)
    dobro = 2 * resto
    return inteiro + (dobro > valor.denominator or (dobro == valor.denominator and inteiro % 2))


@pytest.mark.parametrize("semente", range(12))
def test_venda_sorteada_confere_com_conta_independente(semente):
    """Lucro Real, NFC-e: quantidade fracionada, frete, seguro, outras e desconto na venda e no item."""
    sorte = random.Random(semente)
    itens = []
    for _ in range(sorte.randint(2, 9)):
        itens.append(
            _do_real(
                qCom_dec=f"{sorte.randint(1, 4000) / 1000:.3f}",
                vUnCom_cents=sorte.randint(500, 9999),
                vDesc_cents=sorte.choice([0, 0, 1]),
                ICMS=icms(
                    "20",
                    pICMS_ppm=sorte.choice([70_000, 120_000, 180_000]),
                    pRedBC_ppm=sorte.choice([100_000, 333_300]),
                    pFCP_ppm=sorte.choice([0, 20_000]),
                ),
            )
        )
    valores = [_arredonda(Fraction(i["qCom_dec"]) * i["vUnCom_cents"]) for i in itens]
    descontavel = sum(v - i["vDesc_cents"] for v, i in zip(valores, itens, strict=True))
    da_venda = {
        "vFrete_cents": sorte.randint(0, 3000),
        "vSeg_cents": sorte.randint(0, 99),
        "vOutro_cents": sorte.randint(0, 99),
        "vDesc_cents": sorte.randint(0, max(0, descontavel // 3)),
    }
    pedido = _real(*itens, **da_venda)
    resposta = _aceita(pedido)
    prontos, total = resposta["v2"]["itens"], resposta["v2"]["total"]
    somas = dict.fromkeys(("vBC", "vICMS", "vFCP", "vPIS", "vCOFINS", "vIBS", "vCBS"), 0)
    for enviado, pronto, valor in zip(itens, prontos, valores, strict=True):
        assert pronto["vProd_cents"] == valor
        base = (
            valor
            + sum(pronto.get(f"{c}_cents", 0) for c in ("vFrete", "vSeg", "vOutro"))
            - pronto.get("vDesc_cents", 0)
        )
        regra = enviado["ICMS"]
        bc = _arredonda(Fraction(base * (1_000_000 - regra["pRedBC_ppm"]), 1_000_000))
        valor_icms = _arredonda(Fraction(bc * regra["pICMS_ppm"], 1_000_000))
        fcp = _arredonda(Fraction(bc * regra["pFCP_ppm"], 1_000_000))
        # Lei 10.637/2002, art. 1º, §3º, XIV: só o ICMS próprio, com o FCP que é adicional dele, sai da base.
        pis_base = pronto["PIS"]["vBC_cents"]
        assert pis_base in {base - valor_icms, base - valor_icms - fcp}
        pis = _arredonda(Fraction(pis_base * 16_500, 1_000_000))
        cofins = _arredonda(Fraction(pis_base * 76_000, 1_000_000))
        rtc = base - valor_icms - fcp - pis - cofins
        ibs = _arredonda(Fraction(rtc * 1_000, 1_000_000))
        cbs = _arredonda(Fraction(rtc * 9_000, 1_000_000))
        assert (pronto["ICMS"]["vBC_cents"], pronto["ICMS"]["vICMS_cents"]) == (bc, valor_icms)
        assert pronto["ICMS"].get("vFCP_cents", 0) == fcp
        assert (pronto["PIS"]["vPIS_cents"], pronto["COFINS"]["vCOFINS_cents"]) == (pis, cofins)
        g = pronto["IBSCBS"]["gIBSCBS"]
        assert (g["vBC_cents"], g["vIBS_cents"], g["gCBS"]["vCBS_cents"]) == (rtc, ibs, cbs)
        for nome, parte in zip(somas, (bc, valor_icms, fcp, pis, cofins, ibs, cbs), strict=True):
            somas[nome] += parte
    for nome in ("vBC", "vICMS", "vFCP", "vPIS", "vCOFINS"):
        assert total[f"{nome}_cents"] == somas[nome]
    assert total["IBSCBSTot"]["gIBS"]["vIBS_cents"] == somas["vIBS"]
    assert total["IBSCBSTot"]["gCBS"]["vCBS_cents"] == somas["vCBS"]
    proprio = sum(i["vDesc_cents"] for i in itens)
    for campo, valor in da_venda.items():
        assert total.get(campo, 0) == valor + (proprio if campo == "vDesc_cents" else 0)
    nota = sum(valores) - proprio - 2 * da_venda["vDesc_cents"] + sum(da_venda.values())
    assert total["vNF_cents"] == resposta["total_a_pagar_cents"] == nota
    assert resposta["valor_das_mercadorias_cents"] == sum(valores)


@pytest.mark.parametrize(
    ("total", "pesos", "partes"),
    [
        (100, [9980, 2100], [83, 17]),
        (1, [1, 1, 1], [1, 0, 0]),
        (2, [1, 1, 1], [1, 1, 0]),
        (10, [1, 2, 3], [2, 3, 5]),
        (10, [0, 5], [0, 10]),
        (7, [3, 4], [3, 4]),
    ],
)
def test_rateio_fecha_ao_centavo(total, pesos, partes):
    assert ratear(total, pesos) == partes


def test_rateio_nunca_passa_do_peso():
    sorte = random.Random(7)
    for _ in range(300):
        pesos = [sorte.randint(0, 50) for _ in range(sorte.randint(1, 8))] + [1]
        total = sorte.randint(0, sum(pesos))
        partes = ratear(total, pesos)
        assert sum(partes) == total
        assert all(0 <= parte <= peso for parte, peso in zip(partes, pesos, strict=True))


def test_frete_so_entre_mercadorias_e_desconto_entre_todos():
    servico = {k: v for k, v in item().items() if k != "ICMS"} | {"CFOP": "5933", "ISSQN": ISSQN}
    resposta = _aceita(venda(item(), servico, modelo="55", vFrete_cents=500, vDesc_cents=300))
    mercadoria, servico = resposta["v2"]["itens"]
    assert (mercadoria["vFrete_cents"], mercadoria["vDesc_cents"]) == (500, 150)
    assert "vFrete_cents" not in servico and servico["vDesc_cents"] == 150
    assert servico["ISSQN"]["vISSQN_cents"] == 492  # (10000 - 150) x 5% = 492,5: empate para o par
    total = resposta["v2"]["total"]
    assert (total["vProd_cents"], total["ISSQNtot"]["vServ_cents"]) == (10_000, 10_000)
    assert total["vNF_cents"] == 20_000 + 500 - 300


def test_desconto_proprio_sai_do_peso_do_rateio():
    resposta = _aceita(venda(item(vDesc_cents=10_000), item(), vDesc_cents=100))
    assert [i.get("vDesc_cents") for i in resposta["v2"]["itens"]] == [10_000, 100]


# ------------------------------------------------------------------ quantidade x preço e balança


@pytest.mark.parametrize(
    ("quantidade", "preco", "valor"),
    [
        ("0.345", "29.90", 1032),
        ("0.5", "0.25", 12),
        ("0.5", "0.27", 14),
        ("0.5", "29.97", 1498),
        ("0.0001", "50.0001", 1),
        ("11.7540", "3.3333333333", 3918),
    ],
)
def test_arredondamento_e_o_da_emissao(quantidade, preco, valor):
    """O meio exato vai ao centavo par; é o número do meio que a `/v2` calcula sozinha."""
    resposta = _aceita(venda(item(qCom_dec=quantidade, vUnCom_cents=None, vUnCom_dec=preco)))
    assert resposta["v2"]["itens"][0]["vProd_cents"] == valor


@pytest.mark.parametrize(
    ("gramas", "preco_do_quilo", "etiqueta"),
    [(500, 2997, 1499), (250, 2998, 750), (750, 2998, 2249), (345, 2990, 1032), (500, 25, 13)],
)
def test_etiqueta_da_balanca_vale_no_imposto_e_no_total(gramas, preco_do_quilo, etiqueta):
    """A balança imprime o total com o meio para cima. O imposto e a nota saem do valor impresso, que o cliente pagou."""
    pedido = _real(
        _do_real(qCom_dec=f"{gramas / 1000:.3f}", vUnCom_cents=preco_do_quilo, vProd_cents=etiqueta)
    )
    resposta = _aceita(pedido)
    pronto = resposta["v2"]["itens"][0]
    assert pronto["vProd_cents"] == pronto["ICMS"]["vBC_cents"] == etiqueta
    assert resposta["total_a_pagar_cents"] == etiqueta == resposta["valor_das_mercadorias_cents"]


@pytest.mark.parametrize("cobrado", [1497, 1500])
def test_valor_cobrado_fora_da_tolerancia_e_recusado(cobrado):
    pedido = venda(item(qCom_dec="0.5", vUnCom_cents=2997, vProd_cents=cobrado))
    assert "I11-10 (629)" in _recusas(pedido)["itens[1].vProd"]


# ------------------------------------------------------------------ o que falta


@pytest.mark.parametrize(
    ("codigo", "campo"),
    [(c, campo) for c, campos in CAMPOS_DO_ICMS.items() for campo in ("orig", *campos.exigidos)],
)
def test_cada_campo_exigido_que_falta_e_pendencia(codigo, campo):
    grupo = icms(codigo)
    del grupo[campo]
    regime = "simples_nacional" if len(codigo) == 3 else "lucro_real"
    linha = item(codigo, ICMS=grupo) if len(codigo) == 3 else _do_real(codigo, ICMS=grupo)
    pedido = venda(linha, regime=regime, modelo="55", indFinal="0", indIEDest="1")
    assert _pendencias(pedido) == {f"itens[1].ICMS.{campo}": "CAMPO_NAO_INFORMADO"}


def test_pendencia_diz_de_onde_vem_o_dado():
    grupo = icms("101")
    del grupo["pCredSN_ppm"]
    revenda = {"modelo": "55", "indFinal": "0", "indIEDest": "1"}
    resposta = _calcular(venda(item(), item("101", ICMS=grupo), **revenda))
    assert [i["situacao"] for i in resposta["itens"]] == ["calculado", "pendente"]
    assert resposta["itens"][0]["v2"] is not None and resposta["itens"][1]["v2"] is None
    pendencia = resposta["itens"][1]["pendencias"][0]
    assert pendencia["campo"] == "itens[2].ICMS.pCredSN_ppm"
    assert "contador" in pendencia["detalhe"]


@pytest.mark.parametrize(
    ("linha", "faltam"),
    [
        (item(ICMS=None), {"ICMS.CSOSN"}),
        (item(ICMS={"orig": "0"}), {"ICMS.CSOSN"}),
        (
            item("500", ICMS=icms("500", vBCSTRet_cents=1)),
            {"ICMS.pST_ppm", "ICMS.vICMSSTRet_cents"},
        ),
        (item("500", ICMS=icms("500", pRedBCEfet_ppm=1)), {"ICMS.pICMSEfet_ppm"}),
        (item("900", ICMS=icms("900", pRedBC_ppm=1)), {"ICMS.pICMS_ppm"}),
        (item("61", cProdANP=None), {"cProdANP"}),
        (item(PIS=None, COFINS={}), {"PIS.CST", "COFINS.CST"}),
        (item(IPI={}), {"IPI.CST", "IPI.cEnq"}),
        (item(IBSCBS={}, ICMS={"CSOSN": "102"}), {"ICMS.orig"}),
    ],
)
def test_outros_dados_que_faltam(linha, faltam):
    pedido = venda(linha, modelo="55", indFinal="0", indIEDest="1")
    assert set(_pendencias(pedido)) == {f"itens[1].{campo}" for campo in faltam}


def test_dados_que_faltam_no_regime_normal():
    def faltam(linha: dict[str, Any], **extra: Any) -> set[str]:
        return {
            c.removeprefix("itens[1].") for c in _pendencias(_real(linha, modelo="55", **extra))
        }

    assert faltam(_do_real(ICMS=None)) == {"ICMS.CST"}
    assert faltam(_do_real(IBSCBS=None)) == {"IBSCBS.CST", "IBSCBS.cClassTrib"}
    revenda = {"indFinal": "0", "indIEDest": "1"}
    com_fcp = icms("51", pFCP_ppm=20_000)
    assert faltam(_do_real("51", ICMS=com_fcp), **revenda) == {"ICMS.pFCPDif_ppm"}
    so_icms = icms("90", pICMS_ppm=180_000)
    assert faltam(_do_real("90", ICMS=so_icms), **revenda) == {"ICMS.pFCP_ppm"}
    ipi = {"CST": "50", "cEnq": "999"}
    assert faltam(_do_real(IPI=ipi)) == {"IPI.pIPI_ppm"}
    com_desconto = _do_real(IPI=ipi | {"pIPI_ppm": 50_000}, vDesc_cents=100)
    assert faltam(com_desconto) == {"IPI.vBC_cents"}
    for cst, campos in (("02", {"p"}), ("49", {"p"}), ("03", {"q", "v"})):
        nomes = {"p": "pPIS_ppm", "q": "qBCProd_dec", "v": "vAliqProd_dec"}
        esperados = {f"PIS.{nomes[c]}" for c in campos}
        assert faltam(_do_real(PIS={"CST": cst})) == esperados
    assert faltam(_do_real(IBSCBS={"CST": "410", "cClassTrib": "410013"})) == {"cProdANP"}


def test_dados_do_cabecalho_que_faltam():
    nfe = venda(modelo="55")
    for campo in ("uf_destino", "indFinal", "indIEDest"):
        assert _pendencias({k: v for k, v in nfe.items() if k != campo}) == {
            campo: "CAMPO_NAO_INFORMADO"
        }
    # A escolha do Simples só importa desde 2027, e é cobrada uma vez, não por item.
    janeiro = venda(item(), item(), data_emissao=FEVEREIRO.isoformat())
    assert _pendencias(janeiro) == {"simples_regime_regular": "CAMPO_NAO_INFORMADO"}
    assert {i["situacao"] for i in _calcular(janeiro)["itens"]} == {"pendente"}
    presumido = venda(_do_real(), regime="lucro_presumido")
    assert _pendencias(presumido) == {"excluir_icms_pis_cofins": "CAMPO_NAO_INFORMADO"}
    _aceita(
        venda(_do_real("41"), regime="lucro_presumido")
    )  # sem ICMS na nota, não há o que excluir


def test_st_e_difal_impossiveis_dizem_o_que_conferir():
    st = icms("10", pICMS_ppm=300_000, pMVAST_ppm=0)
    pedido = _real(_do_real("10", ICMS=st), modelo="55", indFinal="0", indIEDest="1")
    resposta = _calcular(pedido)
    assert resposta["itens"][0]["pendencias"][0]["motivo"] == "ICMS_ST_NEGATIVO"
    assert "MVA" in resposta["itens"][0]["pendencias"][0]["detalhe"]


# ------------------------------------------------------------------ o que não cabe


@pytest.mark.parametrize(
    ("pedido", "campo", "trecho"),
    [
        (venda(item("102", ICMS=icms("102", pICMS_ppm=1))), "ICMS.pICMS_ppm", "não pertence"),
        (venda(item("102", ICMS={"orig": "0", "CSOSN": "102", "CST": "00"})), "ICMS", "um só"),
        (venda(item("102", ICMS={"orig": "0", "CSOSN": "999"})), "ICMS.CSOSN", "fora da tabela"),
        (venda(item("102", ICMS={"orig": "0", "CST": "41"})), "ICMS.CST", "(590)"),
        (_real(_do_real(ICMS=icms("102"))), "ICMS.CSOSN", "(591)"),
        (venda(item(PIS={"CST": "10"})), "PIS.CST", "fora da tabela"),
        (venda(item(PIS={"CST": "04", "pPIS_ppm": 1})), "PIS.pPIS_ppm", "não pertence"),
        (venda(item(CFOP="5999")), "CFOP", "(770)"),
        (_real(_do_real(PIS={"CST": "01", "qBCProd_dec": "1"})), "PIS.qBCProd_dec", "não pertence"),
        (_real(_do_real(IBSCBS={"CST": "200", "cClassTrib": "000001"})), "IBSCBS.cClassTrib", "não vale"),
        (_real(_do_real(IBSCBS={**INTEGRAL, "gIBSCBSMono": {}})), "IBSCBS.gIBSCBSMono", "620"),
        (
            venda(item(IPI={"CST": "53", "cEnq": "999", "pIPI_ppm": 1}), modelo="55"),
            "IPI.pIPI_ppm",
            "não pertence",
        ),
        (venda(item("61", cProdANP="210203999")), "ICMS.CST", "(959)"),
    ],
)  # fmt: skip
def test_o_que_nao_cabe_volta_recusado_com_a_regra(pedido, campo, trecho):
    recusas = _recusas(pedido)
    assert trecho in recusas[f"itens[1].{campo}"]


def test_icms_maior_que_o_item():
    """Mil litros num item de R$ 100,00: a base do PIS ficaria negativa."""
    linha = _do_real("02", ICMS=icms("02", qBCMono_dec="1000.0000"))
    assert "passa do valor" in _recusas(_real(linha, modelo="55"))["itens[1].ICMS"]


def test_item_de_servico_nao_leva_icms():
    linha = item(CFOP="5933", ISSQN=ISSQN, IPI={"CST": "53", "cEnq": "999"})
    assert {"itens[1].ICMS", "itens[1].IPI"} <= set(_recusas(venda(linha, modelo="55")))


@pytest.mark.parametrize(
    ("pedido", "motivo"),
    [
        (venda(vDesc_cents=10_001), "DESCONTO_MAIOR_QUE_A_VENDA"),
        (venda(item(vDesc_cents=10_001)), "DESCONTO_MAIOR_QUE_O_ITEM"),
        (venda(item(CFOP="5933", ICMS=None, ISSQN=ISSQN), vFrete_cents=1), "FRETE_SEM_MERCADORIA"),
        (venda(item(vUnCom_cents=None)), "PRECO_UNITARIO"),
        (venda(item(vUnCom_dec="1")), "PRECO_UNITARIO"),
        (venda(item(qCom_dec="0")), "ITEM_SEM_VALOR"),
        (venda(sem_pagamento=True), "NFCE_SEM_PAGAMENTO"),
        (venda(*[item(qCom_dec="1000", vUnCom_cents=9 * 10**11)] * 3), "TOTAL_FORA_DO_LIMITE"),
    ],
)
def test_venda_que_nao_fecha(pedido, motivo):
    assert _motivo(pedido) == motivo


def test_valor_que_nao_cabe_no_pedido_da_v2():
    enorme = venda(item(qCom_dec="99999999999", vUnCom_cents=10**15))
    assert _recusas(enorme)["itens[1].vProd_cents"] == "formato do pedido /v2"


# ------------------------------------------------------------------ PIS, COFINS e IPI


@pytest.mark.parametrize(
    "cst",
    [f"{n:02d}" for n in (*range(1, 10), *range(49, 57), *range(60, 68), *range(70, 76), 98, 99)],
)
@pytest.mark.parametrize("regime", ["simples_nacional", "mei", "lucro_real"])
def test_cada_cst_de_pis_e_cofins(regime, cst):
    """No DAS: 04 a 09 sem valor, 49 a 99 zerado, 01 a 03 pendente. No Real, a conta com o código da loja."""
    grupos: dict[str, Any] = {"PIS": {"CST": cst}, "COFINS": {"CST": cst}}
    if regime == "lucro_real":
        if cst == "03":
            conta = {"qBCProd_dec": "2.5", "vAliqProd_dec": "1.2345"}
            grupos = {k: v | conta for k, v in grupos.items()}
        elif cst in {"02"} or int(cst) >= 49:
            grupos["PIS"]["pPIS_ppm"], grupos["COFINS"]["pCOFINS_ppm"] = 21_000, 99_000
        pedido = _real(_do_real("41", **grupos), modelo="55")
    else:
        pedido = venda(item(**grupos), modelo="55", regime=regime)
        if cst in {"01", "02", "03"}:
            assert _pendencias(pedido) == {
                "itens[1].PIS.CST": "PIS_NO_DAS",
                "itens[1].COFINS.CST": "COFINS_NO_DAS",
            }
            return
    pronto = _aceita(pedido)["v2"]["itens"][0]
    assert pronto["PIS"]["CST"] == pronto["COFINS"]["CST"] == cst
    if regime != "lucro_real" or "04" <= cst <= "09":
        esperado = (None, None) if cst <= "09" else (0, 0)
    else:
        esperado = {"01": (165, 760), "03": (309, 309)}.get(cst, (210, 990))
    assert (pronto["PIS"].get("vPIS_cents"), pronto["COFINS"].get("vCOFINS_cents")) == esperado


def test_outras_operacoes_por_quantidade():
    conta = {"CST": "99", "qBCProd_dec": "2", "vAliqProd_dec": "0.5"}
    pronto = _aceita(_real(_do_real("41", PIS=conta, COFINS=conta)))["v2"]["itens"][0]
    assert pronto["PIS"] == {**conta, "vPIS_cents": 100}


def test_aliquota_no_das_nao_e_aceita_em_silencio():
    pedido = venda(item(PIS={"CST": "99", "pPIS_ppm": 6_500}))
    assert _pendencias(pedido) == {"itens[1].PIS.CST": "PIS_NO_DAS"}


def test_exclusao_do_icms_no_presumido():
    bases = [
        _aceita(venda(_do_real(), regime="lucro_presumido", excluir_icms_pis_cofins=escolha))["v2"][
            "itens"
        ][0]["PIS"]["vBC_cents"]
        for escolha in (False, True)
    ]
    assert bases[0] == 10_000 and bases[1] < 10_000


@pytest.mark.parametrize(
    "cst", ["00", "49", "50", "99", "01", "02", "03", "04", "05", "51", "52", "53", "54", "55"]
)
def test_cada_cst_de_ipi(cst):
    enquadramento = {"02": "301", "52": "301", "04": "001", "54": "001", "05": "101", "55": "101"}
    grupo = {"CST": cst, "cEnq": enquadramento.get(cst, "999")}
    tributado = cst in {"00", "49", "50", "99"}
    if tributado:
        grupo["pIPI_ppm"] = 50_000
    revenda = {"modelo": "55", "indFinal": "0", "indIEDest": "1"}
    resposta = _aceita(_real(_do_real(IPI=grupo), **revenda))
    assert resposta["v2"]["itens"][0]["IPI"].get("vIPI_cents") == (500 if tributado else None)
    assert resposta["acrescimos"]["vIPI_cents"] == (500 if tributado else 0)
    assert resposta["total_a_pagar_cents"] == 10_000 + (500 if tributado else 0)
    # Entre contribuintes, para revenda, o IPI não entra na base do ICMS (LC 87/1996, art. 13, §2º).
    assert resposta["v2"]["itens"][0]["ICMS"]["vBC_cents"] == 10_000
    consumidor = _aceita(_real(_do_real(IPI=grupo), modelo="55"))
    assert consumidor["v2"]["itens"][0]["ICMS"]["vBC_cents"] == (10_500 if tributado else 10_000)
    no_das = venda(item(IPI={k: v for k, v in grupo.items() if k != "pIPI_ppm"}), modelo="55")
    if cst in {"00", "50"}:
        assert _pendencias(no_das) == {"itens[1].IPI.CST": "IPI_NO_DAS"}
    else:
        assert _aceita(no_das)["acrescimos"]["vIPI_cents"] == 0


def test_base_do_ipi_informada_com_desconto():
    ipi = {"CST": "50", "cEnq": "999", "pIPI_ppm": 100_000, "vBC_cents": 10_000}
    resposta = _aceita(_real(_do_real(IPI=ipi, vDesc_cents=1_000), modelo="55"))
    assert resposta["v2"]["itens"][0]["IPI"]["vIPI_cents"] == 1_000
    assert resposta["total_a_pagar_cents"] == 10_000


# ------------------------------------------------------------------ ICMS


def _um(codigo: str, regime: str = "lucro_real", **campos: Any) -> dict[str, Any]:
    linha = (_do_real if regime == "lucro_real" else item)(codigo, ICMS=icms(codigo, **campos))
    pedido = venda(linha, regime=regime, modelo="55", indFinal="0", indIEDest="1")
    return _aceita(pedido)


def test_substituicao_tributaria_soma_ao_total():
    """12% próprios; ST de (100,00 x 1,4) x 18% - 12,00 = 13,20; FCP-ST de 140,00 x 2% = 2,80."""
    resposta = _um("10", pFCPST_ppm=20_000)
    grupo = resposta["v2"]["itens"][0]["ICMS"]
    assert (grupo["vICMS_cents"], grupo["vICMSST_cents"], grupo["vFCPST_cents"]) == (
        1200,
        1320,
        280,
    )
    assert resposta["acrescimos"] == {
        "vST_cents": 1320,
        "vFCPST_cents": 280,
        "vICMSMonoReten_cents": 0,
        "vIPI_cents": 0,
        "vIBS_cents": 0,
        "vCBS_cents": 0,
        "soma_cents": 1600,
    }
    assert resposta["valor_das_mercadorias_cents"] == 10_000
    assert resposta["total_a_pagar_cents"] == resposta["valor_da_nota_cents"] == 11_600


def test_cst_30_retem_o_imposto_da_base_inteira():
    grupo = _um("30")["v2"]["itens"][0]["ICMS"]
    assert grupo["vICMSST_cents"] == 2520  # 140,00 x 18%, sem imposto próprio a deduzir
    assert "vICMS_cents" not in grupo


@pytest.mark.parametrize("codigo", ["201", "202", "203"])
def test_st_do_simples_mantem_o_codigo_da_loja(codigo):
    grupo = _um(codigo, "simples_nacional")["v2"]["itens"][0]["ICMS"]
    assert (grupo["CSOSN"], grupo["vICMSST_cents"]) == (codigo, 1320)
    assert grupo.get("vCredICMSSN_cents") == (136 if codigo == "201" else None)


def test_csosn_900_com_tudo():
    campos = {"pICMS_ppm": 120_000, "pCredSN_ppm": 13_600, **ST}
    grupo = _um("900", "simples_nacional", **campos)["v2"]["itens"][0]["ICMS"]
    assert (grupo["vBC_cents"], grupo["vICMS_cents"]) == (10_000, 1_200)
    assert (grupo["vCredICMSSN_cents"], grupo["vICMSST_cents"]) == (136, 1_320)
    reduzida = {"pICMS_ppm": 120_000, "pRedBC_ppm": 100_000}
    grupo = _um("900", "simples_nacional", **reduzida)["v2"]["itens"][0]["ICMS"]
    assert (grupo["vBC_cents"], grupo["vICMS_cents"]) == (9_000, 1_080)


def test_reducao_com_st_no_simples_nao_tem_regra_publicada():
    """Resolução CGSN 140/2018, art. 28, §3º: a fórmula do optante não prevê redução. Fica com a loja, sem conta inventada."""
    campos = {"pICMS_ppm": 120_000, "pRedBC_ppm": 100_000, **ST}
    pedido = venda(
        item("900", ICMS=icms("900", **campos)), modelo="55", indFinal="0", indIEDest="1"
    )
    assert _pendencias(pedido) == {"itens[1].ICMS.pMVAST_ppm": "ICMS_ST_SN_REDUCAO_SEM_REGRA"}


def test_diferimento_do_icms_e_do_fcp():
    campos = {"pRedBC_ppm": 100_000, "pFCP_ppm": 20_000, "pFCPDif_ppm": 500_000}
    grupo = _um("51", **campos)["v2"]["itens"][0]["ICMS"]
    assert (grupo["vICMSOp_cents"], grupo["vICMSDif_cents"], grupo["vICMS_cents"]) == (
        1620,
        648,
        972,
    )
    assert (grupo["vFCP_cents"], grupo["vFCPDif_cents"], grupo["vFCPEfet_cents"]) == (180, 90, 90)


def test_cst_90_com_valores_e_desoneracao_deduzida():
    deson = {"vICMSDeson_cents": 500, "motDesICMS": "9", "indDeduzDeson": "1"}
    linha = _do_real("90", ICMS=icms("90", pICMS_ppm=180_000, pFCP_ppm=0, **deson))
    escolhas = {"excluir_desonerado_pis_cofins": True, "excluir_desonerado_ibs_cbs": True}
    pedido = _real(linha, modelo="55", indFinal="0", indIEDest="1", **escolhas)
    resposta = _aceita(pedido)
    assert resposta["v2"]["itens"][0]["ICMS"]["vICMS_cents"] == 1_800
    assert resposta["total_a_pagar_cents"] == 9_500


@pytest.mark.parametrize(("codigo", "regime"), [("60", "lucro_real"), ("500", "simples_nacional")])
def test_valores_retidos_vao_como_vieram_e_o_efetivo_e_calculado(codigo, regime):
    fcp = {"vBCFCPSTRet_cents": 12_000, "pFCPSTRet_ppm": 20_000, "vFCPSTRet_cents": 240}
    efetivo = {"pICMSEfet_ppm": 180_000, "pRedBCEfet_ppm": 100_000}
    campos = {**RETIDO, **fcp, "vICMSSubstituto_cents": 1_000}
    grupo = _um(codigo, regime, **campos, **efetivo)["v2"]["itens"][0]["ICMS"]
    assert {k: grupo[k] for k in campos} == campos
    assert (grupo["vBCEfet_cents"], grupo["vICMSEfet_cents"]) == (9_000, 1_620)
    sem = _um(codigo, regime)
    assert "ST_RETIDO_NAO_INFORMADO" in {a["codigo"] for a in sem["avisos"]}


def test_monofasico_com_a_aliquota_da_tabela_e_a_retencao_do_diesel():
    grupo = _um("02", qBCMono_dec="50.0000")["v2"]["itens"][0]["ICMS"]
    assert grupo["vICMSMono_cents"] == round(Fraction(grupo["adRemICMS_dec"]) * 5_000)
    informado = _um("02", adRemICMS_dec=grupo["adRemICMS_dec"])
    assert informado["v2"]["itens"][0]["ICMS"]["adRemICMS_dec"] == grupo["adRemICMS_dec"]
    retido = _um("15", qBCMonoReten_dec="100.0000")
    assert retido["acrescimos"]["vICMSMonoReten_cents"] > 0
    adiado = _um("53", pDif_ppm=500_000)["v2"]["itens"][0]["ICMS"]
    partes = adiado["vICMSMonoDif_cents"] + adiado["vICMSMono_cents"]
    assert partes == adiado["vICMSMonoOp_cents"]


# ------------------------------------------------------------------ outro Estado


def _para_sp(linha: dict[str, Any], regime: str, **extra: Any) -> dict[str, Any]:
    return venda(
        linha | {"CFOP": "6108"}, regime=regime, **({"modelo": "55", "uf_destino": "SP"} | extra)
    )


@pytest.mark.parametrize("regime", ["lucro_real", "simples_excesso_sublimite"])
def test_difal_informado_e_cobrado_quando_falta(regime):
    base = _do_real if regime == "lucro_real" else item
    linha = base("00", ICMS=icms("00", pICMS_ppm=120_000, pFCP_ppm=0))
    assert _pendencias(_para_sp(linha, regime)) == {
        f"itens[1].ICMSUFDest.{campo}": "CAMPO_NAO_INFORMADO"
        for campo in ("metodo", "pICMSUFDest_ppm", "pFCPUFDest_ppm")
    }
    difal = {"metodo": "base_unica", "pICMSUFDest_ppm": 180_000, "pFCPUFDest_ppm": 20_000}
    resposta = _aceita(_para_sp(linha | {"ICMSUFDest": difal}, regime), destinatario=DE_FORA)
    grupo = resposta["v2"]["itens"][0]["ICMSUFDest"]
    assert (grupo["vICMSUFDest_cents"], grupo["vFCPUFDest_cents"]) == (600, 200)
    assert resposta["acrescimos"]["soma_cents"] == 0  # o DIFAL é devido, mas já está no preço
    errado = linha | {"ICMSUFDest": difal | {"pICMSUFDest_ppm": 70_000}}
    assert set(_pendencias(_para_sp(errado, regime)).values()) == {"DIFAL_NEGATIVO"}


@pytest.mark.parametrize("regime", ["simples_nacional", "mei"])
def test_simples_e_mei_sem_difal_com_a_norma_no_aviso(regime):
    resposta = _aceita(
        _para_sp(item(), regime, data_emissao=DEZEMBRO.isoformat())
        | {"itens": [item(CFOP="6102")]},
        destinatario=DE_FORA,
    )
    aviso = next(a for a in resposta["avisos"] if a["codigo"] == "SIMPLES_SEM_DIFAL")
    assert "694" in aviso["fonte"] and "140/2018" in aviso["fonte"] and aviso["item"] == 1
    assert "ICMSUFDest" not in resposta["v2"]["itens"][0]


# ------------------------------------------------------------------ IBS e CBS, e as viradas


@pytest.mark.parametrize("quando", [DEZEMBRO, FEVEREIRO, MAIO])
@pytest.mark.parametrize("modelo", ["55", "65"])
def test_toda_classificacao_ou_sai_aceita_ou_diz_por_que_nao(quando, modelo):
    """Nenhum cClassTrib da tabela pode sair `calculado` e ser recusado pela `/v2`."""
    situacoes: dict[str, int] = {}
    for classe in tabela_de_classificacao()["classificacoes"]:
        grupo = {"CST": classe["cst"], "cClassTrib": classe["codigo"]}
        linha = _do_real("41", PIS={"CST": "08"}, COFINS={"CST": "08"}, IBSCBS=grupo)
        pedido = _real(linha, modelo=modelo, data_emissao=quando.isoformat())
        situacao = _calcular(pedido)["situacao"]
        situacoes[situacao] = situacoes.get(situacao, 0) + 1
        if situacao == "calculado":
            _aceita(pedido)
    assert situacoes["calculado"] > 30 and situacoes["recusado"] and situacoes["pendente"]


def test_aliquota_reduzida_confere_com_conta_independente():
    """200003 (cesta básica, redução de 100%) e 200029 ou outra de 60%: efetiva = alíquota x (1 - redução)."""
    for classe in tabela_de_classificacao()["classificacoes"]:
        reducao = classe["pRedCBS_ppm"]
        if classe["cst"] != "200" or reducao != 600_000:
            continue
        linha = _do_real(
            "41", IBSCBS={"CST": "200", "cClassTrib": classe["codigo"]}, **SEM_CONTRIBUICAO
        )
        pedido = _real(linha, modelo="55", data_emissao=MAIO.isoformat())
        if _calcular(pedido)["situacao"] != "calculado":
            continue
        resposta = _aceita(pedido)
        g = resposta["v2"]["itens"][0]["IBSCBS"]["gIBSCBS"]
        assert g["gCBS"]["gRed"] == {"pRedAliq_ppm": 600_000, "pAliqEfet_ppm": 41_600}
        assert g["gCBS"]["vCBS_cents"] == 416  # 100,00 x 10,4% x 40%
        assert g["vIBS_cents"] == 2 * _arredonda(Fraction(10_000 * 500 * 4, 10_000_000))
        memoria = {m["tributo"]: m for m in resposta["itens"][0]["memoria"]}
        assert (
            memoria["CBS"]["valor"] == "4.16" and classe["codigo"] in memoria["CBS"]["fundamento"]
        )
        return
    raise AssertionError("nenhuma classificação com redução de 60% foi calculada")


def test_ibs_e_cbs_somam_ao_total_so_depois_da_incidencia():
    """100,00 menos ICMS de 18,00 e FCP de 2,00: base de 80,00. CBS de 10,4% e IBS de 0,1%."""
    linha = _do_real(**SEM_CONTRIBUICAO)
    em_maio = _aceita(_real(linha, data_emissao=MAIO.isoformat()))
    assert em_maio["acrescimos"]["vCBS_cents"] == 832
    assert em_maio["acrescimos"]["vIBS_cents"] == 8
    assert em_maio["v2"]["itens"][0]["vItem_cents"] == em_maio["total_a_pagar_cents"] == 10_840
    em_fevereiro = _aceita(_real(_do_real(), data_emissao=FEVEREIRO.isoformat()))
    assert em_fevereiro["acrescimos"]["soma_cents"] == 0
    assert em_fevereiro["total_a_pagar_cents"] == 10_000
    assert "vItem_cents" not in em_fevereiro["v2"]["itens"][0]


def test_a_mesma_venda_muda_em_cada_virada():
    """31/12/2026, 01/01/2027, 28/02/2027 e 01/03/2027: o PIS sai do total e o IBS e a CBS entram em 1º de março."""
    resumo = {}
    for dia in (date(2026, 12, 31), date(2027, 1, 1), date(2027, 2, 28), date(2027, 3, 1)):
        resposta = _aceita(_real(_do_real(), data_emissao=dia.isoformat()))
        pronto = resposta["v2"]["itens"][0]
        resumo[dia] = (
            "PIS" in pronto,
            pronto["IBSCBS"]["gIBSCBS"]["gCBS"]["pCBS_ppm"],
            "vItem_cents" in pronto,
        )
        avisos = {a["codigo"] for a in resposta["avisos"]}
        assert ("PIS_COFINS_FORA_DA_NOTA" in avisos) == (dia >= date(2027, 3, 1))
    assert resumo == {
        date(2026, 12, 31): (True, 9_000, False),
        date(2027, 1, 1): (True, 104_000, False),
        date(2027, 2, 28): (True, 104_000, False),
        date(2027, 3, 1): (False, 104_000, True),
    }


def test_nfe_do_simples_dispensa_pis_desde_2027():
    linha = item(**SEM_CONTRIBUICAO)
    em_2026 = venda(linha, modelo="55", data_emissao="2026-12-31")
    assert set(_pendencias(em_2026)) == {"itens[1].PIS.CST", "itens[1].COFINS.CST"}
    _aceita(venda(linha, modelo="55", data_emissao="2027-01-01", simples_regime_regular=False))
    _aceita(venda(linha))  # na NFC-e do Simples o grupo nunca foi exigido


def test_nota_do_simples_sem_gtribsn_e_aceita_e_avisada():
    """Não há regra publicada que recuse a nota sem o grupo: o aviso cita a nota técnica e a falta do algoritmo."""
    for modelo in ("55", "65"):
        for dia in ("2027-03-01", "2027-04-26", "2027-12-31"):
            pedido = venda(item(), modelo=modelo, data_emissao=dia, simples_regime_regular=False)
            resposta = _aceita(pedido)
            assert "IBSCBS" not in resposta["v2"]["itens"][0]
            aviso = next(a for a in resposta["avisos"] if a["codigo"] == "SIMPLES_SEM_GTRIBSN")
            assert "2026.005" in aviso["fonte"] and "não foi publicado" in aviso["mensagem"]


def test_simples_com_opcao_pelo_regime_regular():
    linha = item(IBSCBS=INTEGRAL)
    resposta = _aceita(venda(linha, data_emissao=MAIO.isoformat(), simples_regime_regular=True))
    g = resposta["v2"]["itens"][0]["IBSCBS"]["gIBSCBS"]
    assert (g["vBC_cents"], g["gCBS"]["vCBS_cents"], g["vIBS_cents"]) == (10_000, 1_040, 10)
    assert resposta["total_a_pagar_cents"] == 11_050
    assert resposta["v2"]["emitente"] == {"crt": "1", "tpRegimeIBSCBS": "1"}


def test_excesso_de_sublimite_destaca_icms_e_ibs():
    """CRT 2: ICMS com CST, PIS e COFINS no DAS. Sem a opção, o IBS sai no item e a CBS fica no DAS, com zero."""
    regime = {"regime": "simples_excesso_sublimite", "data_emissao": MAIO.isoformat()}
    linha = item("00", IBSCBS=INTEGRAL)
    sem = _aceita(venda(linha, **regime, simples_regime_regular=False))
    g = sem["v2"]["itens"][0]["IBSCBS"]["gIBSCBS"]
    assert (g["vIBS_cents"], g["gCBS"]) == (8, {"pCBS_ppm": 0, "vCBS_cents": 0})
    assert sem["v2"]["itens"][0]["ICMS"]["vICMS_cents"] == 1_800
    assert {"CBS_NO_DAS"} <= {a["codigo"] for a in sem["avisos"]}
    com = _aceita(venda(linha, **regime, simples_regime_regular=True))
    assert com["v2"]["itens"][0]["IBSCBS"]["gIBSCBS"]["gCBS"]["vCBS_cents"] == 832
    reduzida = item("41", IBSCBS={"CST": "200", "cClassTrib": "200003"})
    zero = _aceita(venda(reduzida, **regime, simples_regime_regular=False))
    vermelho = zero["v2"]["itens"][0]["IBSCBS"]["gIBSCBS"]["gCBS"]["gRed"]
    assert vermelho["pAliqEfet_ppm"] == 0


def test_cbs_de_2028_e_informada():
    linha = _do_real(**SEM_CONTRIBUICAO)
    pedido = _real(linha, data_emissao="2028-01-10")
    assert _pendencias(pedido) == {"aliquota_cbs_ppm": "CAMPO_NAO_INFORMADO"}
    resposta = _calcular(pedido | {"aliquota_cbs_ppm": 90_000})
    g = resposta["v2"]["itens"][0]["IBSCBS"]["gIBSCBS"]
    assert (g["gCBS"]["pCBS_ppm"], g["gCBS"]["vCBS_cents"]) == (90_000, 720)


def test_ano_sem_aliquota_do_ibs_fica_pendente():
    """A alíquota da CBS não resolve, e por isso não é ela que se pede."""
    for extra in ({}, {"aliquota_cbs_ppm": 90_000}):
        pedido = _real(_do_real(**SEM_CONTRIBUICAO), data_emissao="2029-01-10", **extra)
        assert _pendencias(pedido) == {
            "itens[1].IBSCBS.cClassTrib": "IBS_SEM_ALIQUOTA_FIXADA_EM_LEI"
        }


def test_o_mesmo_dado_que_falta_em_dois_tributos_e_pedido_uma_vez():
    linha = _do_real("02", IBSCBS={"CST": "620", "cClassTrib": "620001"})
    del linha["cProdANP"]
    resposta = _calcular(_real(linha, modelo="55"))
    campos = [p["campo"] for p in resposta["itens"][0]["pendencias"]]
    assert campos.count("itens[1].cProdANP") == 1


def test_produto_fora_da_tabela_do_monofasico():
    linha = _do_real("02", ICMS=icms("02", qBCMono_dec="1.0000"), cProdANP="999999999")
    assert any("959" in regra for regra in _recusas(_real(linha, modelo="55")).values())


def test_servico_e_difal_incompletos():
    sem_exigibilidade = {k: v for k, v in ISSQN.items() if k != "indISS"}
    servico = venda(item(CFOP="5933", ICMS=None, ISSQN=sem_exigibilidade), modelo="55")
    assert _pendencias(servico) == {"itens[1].ISSQN.indISS": "CAMPO_NAO_INFORMADO"}
    interestadual = icms("00", pICMS_ppm=120_000, pFCP_ppm=0)
    linha = _do_real("00", ICMS=interestadual, ICMSUFDest={"metodo": "base_unica"})
    assert {"itens[1].ICMSUFDest.pICMSUFDest_ppm", "itens[1].ICMSUFDest.pFCPUFDest_ppm"} <= set(
        _pendencias(_para_sp(linha, "lucro_real"))
    )


def test_combustivel_com_ibs_e_cbs_prontos():
    """CST 620: o grupo da loja vai como veio, e a soma dele entra no total da nota."""
    mono = {
        "gIBSMonoAdValorem": {
            "gMonoPadrao": {
                "vBCMono_cents": 10_000,
                "pAliqMonoUF_ppm": 500,
                "vIBSMonoUF_cents": 5,
                "pAliqMonoMun_ppm": 500,
                "vIBSMonoMun_cents": 5,
                "vIBSMono_cents": 10,
            }
        },
        "gCBSMonoAdRem": {
            "gMonoPadrao": {
                "qBCMono_dec": "10.0000",
                "adRemCBS_dec": "0.2000",
                "vCBSMono_cents": 200,
            }
        },
        "vTotIBSMonoItem_cents": 10,
        "vTotCBSMonoItem_cents": 200,
    }
    linha = _do_real(
        "61",
        IBSCBS={"CST": "620", "cClassTrib": "620001", "gIBSCBSMono": mono},
        **SEM_CONTRIBUICAO,
    )
    resposta = _aceita(_real(linha, modelo="55", data_emissao=MAIO.isoformat()))
    assert resposta["v2"]["itens"][0]["IBSCBS"]["gIBSCBSMono"] == mono
    assert resposta["acrescimos"]["soma_cents"] == 210
    assert resposta["total_a_pagar_cents"] == 10_210


def test_combustivel_com_campo_desconhecido_e_recusado_pelo_leiaute():
    grupo = {"CST": "620", "cClassTrib": "620001", "gIBSCBSMono": {"vInventado_cents": 1}}
    pedido = _real(_do_real("61", IBSCBS=grupo), modelo="55", data_emissao=FEVEREIRO.isoformat())
    assert any("vInventado" in campo for campo in _recusas(pedido))


def test_combustivel_com_grupo_errado_e_recusado_pela_regra():
    mono = {"gIBSMonoAdRem": {"gMonoRet": {"vIBSMonoRet_cents": 11}}}
    grupo = {"CST": "620", "cClassTrib": "620006", "gIBSCBSMono": mono}
    pedido = _real(_do_real("61", IBSCBS=grupo), modelo="55", data_emissao=FEVEREIRO.isoformat())
    assert any("UB85a-10" in regra for regra in _recusas(pedido).values())


# ------------------------------------------------------------------ notas que não são venda


SEM_COBRANCA = (
    "5910",
    "5912",
    "5915",
    "5917",
    "5904",
    "1913",
    "1916",
    "1904",
    "5152",
    "5927",
    "5117",
    "5116",
)
#: O código que cabe em toda nota que não é venda, por regime.
DE_REMESSA = {"simples_nacional": "102", "mei": "400", "lucro_real": "41"}


@pytest.mark.parametrize("regime", list(DE_REMESSA))
@pytest.mark.parametrize("cfop", [*SEM_COBRANCA, "5922", "1102"])
def test_cfop_que_nao_e_venda(cfop, regime):
    base = _do_real if regime == "lucro_real" else item
    linha = base(DE_REMESSA[regime], CFOP=cfop)
    for quem in ({"indFinal": "0", "indIEDest": "1"}, {"indFinal": "1", "indIEDest": "9"}):
        resposta = _aceita(venda(linha, regime=regime, modelo="55", **quem))
        assert resposta["valor_da_nota_cents"] == 10_000
        if cfop in SEM_COBRANCA:
            assert resposta["total_a_pagar_cents"] == 0 and "tPag 90" in resposta["razao_do_total"]
        else:
            assert resposta["total_a_pagar_cents"] == 10_000 and resposta["razao_do_total"] is None


def test_quem_manda_no_pagamento_e_a_loja():
    remessa = venda(item(CFOP="5912"), modelo="55")
    assert _aceita(remessa | {"sem_pagamento": False})["total_a_pagar_cents"] == 10_000
    comum = _aceita(venda(modelo="55", sem_pagamento=True))
    assert comum["total_a_pagar_cents"] == 0 and "a loja informou" in comum["razao_do_total"]
    misturada = venda(item(), item(CFOP="5910"), modelo="55")
    assert _aceita(misturada)["total_a_pagar_cents"] == 20_000
    brinde = _aceita(venda(item(CFOP="5910")))  # a NFC-e não aceita tPag 90 (899)
    assert brinde["total_a_pagar_cents"] == 10_000


@pytest.mark.parametrize(
    ("cfops", "regra"),
    [(("1918",), "(328)"), (("1202",), "(328)"), (("5102", "1102"), "(518)"), (("1102", "5102"), "(519)"),
     (("7102",), "(731)"), (("6102",), "(732)")],
)  # fmt: skip
def test_cfop_que_nao_cabe_e_explicado(cfops, regra):
    recusas = _recusas(venda(*[item(CFOP=c) for c in cfops], modelo="55"))
    assert any(regra in texto for campo, texto in recusas.items() if campo.endswith(".CFOP"))


# ------------------------------------------------------------------ avisos, identidade e rede


def test_avisos_do_imposto_seletivo_e_do_ipi():
    cerveja = _do_real(NCM="22030000", **SEM_CONTRIBUICAO)
    em_maio = _calcular(_real(cerveja, data_emissao=MAIO.isoformat()))
    assert "IMPOSTO_SELETIVO_FORA_DO_CALCULO" in {a["codigo"] for a in em_maio["avisos"]}
    assert not _calcular(_real(_do_real(NCM="22030000")))["avisos"]
    fabrica = _calcular(_real(_do_real(CFOP="5101"), modelo="55"))
    assert {a["codigo"] for a in fabrica["avisos"]} == {"IPI_NAO_INFORMADO"}


def test_id_do_calculo_e_do_pedido():
    um, outro = _calcular(venda()), _calcular(venda(item(qCom_dec="3")))
    assert um["v2"]["calculo"] == _calcular(venda())["v2"]["calculo"]
    assert um["v2"]["calculo"]["id"] != outro["v2"]["calculo"]["id"]
    assert um["v2"]["calculo"]["arredondamento"] == "nbr5891-half-even-v1"


def test_maximo_de_itens_do_leiaute():
    resposta = _aceita(venda(*[item() for _ in range(990)], vDesc_cents=777))
    assert resposta["v2"]["total"]["vDesc_cents"] == 777 and len(resposta["v2"]["itens"]) == 990
    with pytest.raises(ValueError):
        TributosDaVendaIn(**venda(*[item() for _ in range(991)]))


def test_calculo_sem_internet_e_sem_certificado(monkeypatch):
    """Qualquer conexão falha o teste. Nenhum certificado é passado: a função só recebe o pedido."""

    def proibido(*_: object, **__: object) -> None:
        raise AssertionError("o cálculo abriu conexão")

    for nome in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, nome, proibido)
    monkeypatch.setattr(socket, "getaddrinfo", proibido)
    with pytest.raises(AssertionError):
        socket.create_connection(("127.0.0.1", 9))
    assert _calcular(_real(_do_real()))["situacao"] == "calculado"
    assert _calcular(venda(item("02", ICMS=icms("02")), modelo="55"))["itens"][0]["memoria"]


# ------------------------------------------------------------------ pela rota, até o XSD


async def test_venda_mista_sai_pela_rota_e_valida_no_xsd(cliente, tenant_pronto) -> None:
    """Mercadoria com ST e IPI, mercadoria fracionada, serviço com ISS retido, frete e desconto da venda."""
    servico = {k: v for k, v in _do_real().items() if k != "ICMS"}
    servico |= {"CFOP": "5933", "ISSQN": ISSQN | {"vISSRet_cents": 100}, "vUnCom_cents": 6_500}
    pedido = _real(
        _do_real("10", IPI={"CST": "50", "cEnq": "999", "pIPI_ppm": 50_000, "vBC_cents": 10_000}),
        _do_real("00", qCom_dec="0.345", vUnCom_cents=2_990, IPI={"CST": "53", "cEnq": "999"}),
        servico,
        modelo="55",
        indFinal="0",
        indIEDest="1",
        vFrete_cents=1_001,
        vDesc_cents=333,
    )
    resposta = await calcular(cliente, tenant_pronto, pedido)
    nfe = await emitir(cliente, tenant_pronto, pedido, resposta)
    assert nfe.findtext(f".//{NS}vISSRet") == "1.00"
    total = nfe.find(f".//{NS}ICMSTot")
    assert int(total.findtext(f"{NS}vNF").replace(".", "")) == resposta["total_a_pagar_cents"]
    assert total.findtext(f"{NS}vFrete") == "10.01" and total.findtext(f"{NS}vDesc") == "3.33"


async def test_difal_e_etiqueta_pela_rota(cliente, tenant_pronto) -> None:
    difal = {"metodo": "base_dupla", "pICMSUFDest_ppm": 180_000, "pFCPUFDest_ppm": 0}
    linha = _do_real(ICMS=icms("00", pICMS_ppm=120_000, pFCP_ppm=0), ICMSUFDest=difal, CFOP="6108")
    linha |= {"qCom_dec": "0.500", "vUnCom_cents": 2_997, "vProd_cents": 1_499}
    pedido = _real(linha, modelo="55", uf_destino="SP")
    resposta = await calcular(cliente, tenant_pronto, pedido)
    nfe = await emitir(cliente, tenant_pronto, pedido, resposta, destinatario=DE_FORA)
    assert nfe.findtext(f".//{NS}prod/{NS}vProd") == "14.99"
    assert nfe.find(f".//{NS}ICMSUFDest") is not None


async def test_rota_exige_chave_e_recusa_o_que_nao_conhece(cliente, tenant_pronto) -> None:
    assert (await cliente.post(ROTA, json=venda())).status_code == 401
    for pedido in (
        venda(item(ICMS=icms("102", vBC_cents=1))),
        venda(regime="lucro_arbitrado"),
        venda(item(qCom_dec="1.00001")),
        venda(data_emissao="2026-13-01"),
    ):
        r = await cliente.post(ROTA, headers=tenant_pronto["cabecalho"], json=pedido)
        assert r.status_code == 422, r.text
    corpo = await calcular(cliente, tenant_pronto, venda(vDesc_cents=10_001), espera=422)
    assert corpo["codigo"] == "PEDIDO_INVALIDO" and corpo["motivo"] == "DESCONTO_MAIOR_QUE_A_VENDA"
