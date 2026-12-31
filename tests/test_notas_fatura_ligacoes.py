"""Cada total das quatro notas-fatura soma o campo certo, com sinal e com o fecho do regime, e o impresso repete o XML.

Um item com todos os valores que o modelo totaliza e a devolução dele com um centavo a mais em cada um: a soma com sinal
dá -0,01 em todos os totais. Antes da NT 2027.001 cada um é recusado com o código do Anexo I do modelo (NF3e pp. 21 a 23,
NFCom pp. 18 a 20, NFAg pp. 21 a 23, NFGás pp. 21 e 22); desde ela (§5.4, §7.4 ou §8.4, resíduo) todos vão como 0,00.
"""

from __future__ import annotations

import copy
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest
from app.danfe.base import gerar
from app.danfe.nf3e import extrair_danf3e, gerar_danf3e, total_da_coluna
from app.danfe.nfag import extrair_danfag
from app.danfe.nfcom import extrair_danfecom
from app.danfe.nfgas import extrair_danfgas
from app.dfe_servicos import totais as nucleo
from app.nf3e import gerador as nf3e_gerador
from app.nf3e.pedido import NF3eIn
from app.nfag import gerador as nfag_gerador
from app.nfag import pedido as nfag
from app.nfcom import gerador as nfcom_gerador
from app.nfcom import pedido as nfcom
from app.nfgas import gerador as nfgas_gerador
from app.nfgas import pedido as nfgas
from lxml import etree

from tests import nfag_comum, nfcom_comum, nfgas_comum
from tests.golden_pdf import texto_normalizado
from tests.notas_fatura_comum import (
    DEDUCAO,
    SOMA,
    devolver,
    documento_v2,
    imposto,
    itens,
    linha,
    pedido,
    prod,
)
from tests.test_aviso_total_dfe import ANTES, _pedido_em_tags
from tests.test_notas_fatura_totais import HOMOLOGACAO
from tests.test_notas_fatura_totais import _circuitos_limpos as _circuitos_limpos
from tests.test_notas_fatura_totais import cabecalho as cabecalho

ANTERIOR = nucleo.Regime(date(2026, 12, 31), homologacao=True)
ADEQUADO = nucleo.Regime(date(2027, 1, 11), homologacao=True)
MODULOS = {"nfcom": nfcom, "nfag": nfag, "nfgas": nfgas}
RETENCOES = {"vRetPIS_cents": 21, "vRetCofins_cents": 22, "vRetCSLL_cents": 23, "vIRRF_cents": 24}
PIS = {"CST": "01", "vBC_cents": 100, "pPIS_ppm": 1, "vPIS_cents": 11}
COFINS = {"CST": "01", "vBC_cents": 100, "pCOFINS_ppm": 1, "vCOFINS_cents": 12}
ICMS90 = {
    "CST": "90",
    "vBC_cents": 31,
    "pICMS_ppm": 1,
    "vICMS_cents": 32,
    "vICMSDeson_cents": 33,
    "cBenef": "SC123456",
    "pFCP_ppm": 1,
    "vFCP_cents": 34,
}
#: Os valores que o item leva, além dos do pedido-base.
IMPOSTO: dict[str, dict[str, Any]] = {
    "nf3e": {
        "ICMS": ICMS90,
        "PIS": PIS,
        "COFINS": COFINS,
        "PISEfet": {"vBCPISEfet_cents": 100, "pPISEfet_ppm": 1, "vPISEfet_cents": 13},
        "COFINSEfet": {"vBCCOFINSEfet_cents": 100, "pCOFINSEfet_ppm": 1, "vCOFINSEfet_cents": 14},
    },
    "nfcom": {
        "ICMS90": ICMS90,
        "PIS": PIS,
        "COFINS": COFINS,
        "FUST": {"vBC_cents": 100, "pFUST_ppm": 1, "vFUST_cents": 15},
        "FUNTTEL": {"vBC_cents": 100, "pFUNTTEL_ppm": 1, "vFUNTTEL_cents": 16},
    },
    "nfag": {
        "PIS": PIS,
        "COFINS": COFINS,
        "TFS": {"vBCTFS_cents": 100, "pTFS_ppm": 1, "vTFS_cents": 17},
        "TFU": {"vBCTFU_cents": 100, "pTFU_ppm": 1, "vTFU_cents": 18},
        "retTrib": RETENCOES,
    },
    "nfgas": {
        "ICMS70": {
            "CST": "70",
            "modBC": "1",
            "pRedBC_ppm": 1,
            "vBC_cents": 31,
            "pICMS_ppm": 1,
            "vICMS_cents": 32,
            "vICMSDeson_cents": 33,
            "motDesICMS": "9",
            "vBCFCP_cents": 100,
            "pFCP_ppm": 1,
            "vFCP_cents": 34,
            "modBCST": "2",
            "vBCST_cents": 35,
            "pICMSST_ppm": 1,
            "vICMSST_cents": 36,
            "vBCFCPST_cents": 100,
            "pFCPST_ppm": 1,
            "vFCPST_cents": 37,
        },
        "PIS": PIS,
        "COFINS": COFINS,
        "TxReg": {"vBC_cents": 100, "pTaxa_ppm": 1, "vTaxa_cents": 19},
        "retTrib": RETENCOES,
    },
}
SEM_REGRA = "XSD do leiaute: o campo não admite valor negativo"
MOC_NF3E = nf3e_gerador._MOC
#: total: o código que recusa a soma negativa dele, copiado do Anexo I de cada modelo.
CODIGOS: dict[str, dict[str, str]] = {
    "nf3e": {
        "ICMSTot.vBC": f"{MOC_NF3E}, G123 (489)",
        "ICMSTot.vICMS": f"{MOC_NF3E}, G125 (504)",
        "ICMSTot.vICMSDeson": f"{MOC_NF3E}, G129 (490)",
        "ICMSTot.vFCP": f"{MOC_NF3E}, G135 (493)",
        "vPIS": f"{MOC_NF3E}, G139 (495)",
        "vCOFINS": f"{MOC_NF3E}, G141 (496)",
        "vProd": f"{MOC_NF3E}, G143 (497)",
        "vCOFINSEfet": f"{MOC_NF3E}, G145 (498)",
        "vPISEfet": f"{MOC_NF3E}, G147 (499)",
    },
    "nfcom": {
        "ICMSTot.vBC": "G106 (rejeição 500)",
        "ICMSTot.vICMS": "G108 (rejeição 501)",
        "ICMSTot.vICMSDeson": "G111 (rejeição 502)",
        "ICMSTot.vFCP": "G113 (rejeição 503)",
        "vPIS": "G115 (rejeição 504)",
        "vCOFINS": "G117 (rejeição 505)",
        "vFUST": "G119 (rejeição 506)",
        "vFUNTTEL": "G121 (rejeição 507)",
        "vDesc": "G131 (rejeição 512)",
        "vOutro": "G133 (rejeição 513)",
        "vProd": "G135 (rejeição 514)",
        "vNF": SEM_REGRA,
    },
    "nfag": {
        "vProd": "NT 2027.001 v1.00 da NFAg §§5.3.1 e 5.5",
        "vPIS": "G168 (rejeição 504)",
        "vCOFINS": "G169 (rejeição 505)",
        "vTFU": "G170 (rejeição 506)",
        "vTFS": "G171 (rejeição 507)",
        "vRetTribTot.vRetPIS": "G172 (rejeição 508)",
        "vRetTribTot.vRetCofins": "G173 (rejeição 509)",
        "vRetTribTot.vRetCSLL": "G174 (rejeição 510)",
        "vRetTribTot.vIRRF": "G175 (rejeição 511)",
    },
    "nfgas": {
        "ICMSTot.vBC": "G125 (rejeição 500)",
        "ICMSTot.vBCST": "G126a (rejeição 491)",
        "ICMSTot.vICMS": "G127 (rejeição 501)",
        "ICMSTot.vST": "G129a (rejeição 492)",
        "ICMSTot.vICMSDeson": "G130 (rejeição 502)",
        "ICMSTot.vFCP": "G132 (rejeição 503)",
        "ICMSTot.vFCPST": SEM_REGRA,
        "vPIS": "G134 (rejeição 504)",
        "vCOFINS": "G136 (rejeição 505)",
        "vTxReg": "G138 (rejeição 506)",
        "vRetTribTot.vRetCSLL": "G140 (rejeição 510)",
        "vRetTribTot.vIRRF": "G142 (rejeição 511)",
        "vRetTribTot.vRetPIS": "G144 (rejeição 508)",
        "vRetTribTot.vRetCofins": "G146 (rejeição 509)",
        "vProd": "G148 (rejeição 514)",
    },
}
MODELOS = tuple(CODIGOS)


def _mais_um_centavo(valor: Any) -> Any:
    if isinstance(valor, dict):
        return {k: v + 1 if k.endswith("_cents") else _mais_um_centavo(v) for k, v in valor.items()}
    return valor


def _corpo(modelo: str) -> dict[str, Any]:
    corpo = _pedido_em_tags(modelo, ANTES)
    grupos = {**IMPOSTO[modelo], "IBSCBS": {"CST": "410", "cClassTrib": "410999"}}
    if modelo == "nfgas":
        grupos["orig"] = "0"
    item = itens(modelo, corpo)[0]
    if modelo == "nf3e":
        for grupo in ("ICMS", "PIS", "COFINS", "IBSCBS"):
            item.pop(grupo, None)
        item |= grupos
    else:
        item["imposto"] = grupos
    if modelo == "nfcom":
        item["prod"] |= {"vDesc_cents": 41, "vOutro_cents": 42}
    volta = devolver(modelo, copy.deepcopy(item))
    if modelo == "nf3e":
        volta = _mais_um_centavo(volta)
    else:
        volta |= {g: _mais_um_centavo(volta[g]) for g in ("prod", "imposto")}
    itens(modelo, corpo)[:] = [item, volta]
    return corpo


def _calcular(modelo: str, regime: nucleo.Regime) -> tuple[Any, Any]:
    corpo = _corpo(modelo)
    if modelo == "nf3e":
        documento: Any = NF3eIn.model_validate(corpo)
        return documento, nf3e_gerador.calcular_totais(documento, regime)
    modulo = MODULOS[modelo]
    classe = {
        "nfcom": nfcom.DocumentoNFComIn,
        "nfag": nfag.DocumentoNFAgIn,
        "nfgas": nfgas.DocumentoNFGasIn,
    }[modelo]
    documento = classe.model_validate(corpo["documento"])
    return documento, modulo.calcular_totais(documento, regime=regime)


@pytest.mark.parametrize("modelo", MODELOS)
def test_um_centavo_negativo_em_cada_total_e_recusado_com_o_codigo_do_modelo(modelo: str) -> None:
    documento, totais = _calcular(modelo, ANTERIOR)
    achados: dict[str, str] = {}

    class Coletor:
        def add(self, codigo: Any, **detalhe: Any) -> None:
            if (regra := str(detalhe.get("regra", ""))).endswith(": soma negativa"):
                achados[detalhe["campo"].removeprefix("total.")] = regra.removesuffix(
                    ": soma negativa"
                )

    if modelo == "nf3e":
        assert {valor for _, _, valor in totais.pares()} == {-1}
        nucleo.conferir_negativos(Coletor().add, totais.pares(), nf3e_gerador.NEGATIVOS)
    else:
        MODULOS[modelo]._conferir_totais(Coletor(), documento.total, totais)
    assert achados == CODIGOS[modelo]


@pytest.mark.parametrize("modelo", MODELOS)
def test_um_centavo_negativo_em_cada_total_vai_como_zero_desde_a_adequacao(modelo: str) -> None:
    _, totais = _calcular(modelo, ADEQUADO)
    calculado = {nome: getattr(totais, nome) for nome in totais.__slots__ if nome != "ibscbs"}
    assert {nome: v for nome, v in calculado.items() if v not in (0, None)} == {}


@pytest.mark.parametrize("modelo", ["nfag", "nfgas"])
def test_valor_liquido_negativo_vai_como_zero_na_transicao(modelo: str) -> None:
    """O valor líquido está na lista da disposição transitória: de 01/01/2027 à véspera, qualquer soma negativa vira zero."""
    documento, _ = _calcular(modelo, ADEQUADO)
    for det, liquido in zip(documento.det, (100, 105), strict=True):
        det.prod.vProdLiq_cents = liquido
    na_transicao = nucleo.Regime(date(2027, 1, 10), homologacao=True)
    calcular = MODULOS[modelo].calcular_totais
    assert calcular(documento, regime=ANTERIOR).vProdLiq == -5
    assert calcular(documento, regime=na_transicao).vProdLiq == 0
    assert calcular(documento, regime=ADEQUADO).vProdLiq == -5


# -------------------------------------------------------------------------------------------- impressos


def _xml(modelo: str) -> bytes:
    documento, totais = _calcular(modelo, ADEQUADO)
    gerador, comum, emitente = {
        "nfcom": (nfcom_gerador, nfcom_comum, nfcom.EmitenteNFComIn),
        "nfag": (nfag_gerador, nfag_comum, nfag.EmitenteNFAgIn),
        "nfgas": (nfgas_gerador, nfgas_comum, nfgas.EmitenteNFGasIn),
    }[modelo]
    identificacao = gerador.Identificacao(
        serie=1,
        numero=7,
        cnf="1234567",
        ambiente="2",
        dh_emissao=datetime.fromisoformat(HOMOLOGACAO),
    )
    _, raiz = gerador.gerar(
        emitente.model_validate(comum.emitente()), documento, identificacao, totais, cuf="43"
    )
    return etree.tostring(raiz)


@pytest.mark.parametrize(
    ("modelo", "extrair"), [("nfag", extrair_danfag), ("nfgas", extrair_danfgas)]
)
def test_linha_total_do_danfag_e_do_danfgas_repete_o_zero_do_xml(modelo: str, extrair: Any) -> None:
    xml = _xml(modelo)
    assert sum(item.valor for item in extrair(xml).itens) == Decimal("-0.01")
    texto = texto_normalizado(gerar(modelo, xml, formato=f"da{modelo}"))
    assert "TOTAL 0,00" in texto and "TOTAL -0,01" not in texto


def test_danfgas_imprime_negativo_o_icms_do_item_devolvido() -> None:
    """Anexo II da NFGás, p. 9: o item de devolução sai negativo, e o de dedução também."""
    primeiro, volta = extrair_danfgas(_xml("nfgas")).itens
    assert (primeiro.base_icms, primeiro.tributos[-1]) == ("0,31", ("0,0001%", Decimal("0.32")))
    assert (volta.base_icms, volta.tributos[-1]) == ("-0,32", ("0,0001%", Decimal("-0.33")))


def test_danfecom_repete_o_zero_do_xml_e_soma_os_tributos_com_sinal() -> None:
    dados = extrair_danfecom(_xml("nfcom"))
    total = dados.itens[-1]
    assert (total.descricao, total.valor, total.pis_cofins, total.icms) == (
        "TOTAL",
        "0,00",
        "0,00",
        "0,00",
    )
    assert dados.impostos == [
        (nome, "-0,01", "0,0001", "0,00") for nome in ("PIS", "COFINS", "FUST", "FUNTTEL")
    ]


@pytest.mark.parametrize("modelo", ["nf3e"])
async def test_danf3e_repete_o_zero_do_xml(cliente, cabecalho, modelo: str) -> None:
    """Item, devolução dele, dedução de R$ 0,61 com PIS de R$ 0,01 e item de R$ 0,60: `vProd` e PIS somam -0,01."""
    corpo = pedido(modelo, HOMOLOGACAO, v_prod=0)
    cheio = itens(modelo, corpo)[0]
    deducao = linha(modelo, 61, cclass=DEDUCAO[modelo])
    imposto(modelo, deducao)["PIS"] = {
        "CST": "01",
        "vBC_cents": 61,
        "pPIS_ppm": 16500,
        "vPIS_cents": 1,
    }
    itens(modelo, corpo).extend(
        [
            devolver(modelo, copy.deepcopy(cheio)),
            deducao,
            linha(modelo, 60, cclass=SOMA[modelo]),
        ]
    )
    assert prod(modelo, cheio)["vProd_cents"] == 12000
    raiz = await documento_v2(cliente, modelo, cabecalho, corpo)
    texto = texto_normalizado(gerar_danf3e(etree.tostring(raiz)))
    dados = extrair_danf3e(etree.tostring(raiz))
    assert sum(item.coluna("valor") for item in dados.itens) == Decimal("-0.01")
    assert {total_da_coluna(dados.itens, c) for c in ("valor", "pis_cofins", "base", "icms")} == {0}
    assert "TOTAL 0,00 0,00 0,00 0,00" in texto
    assert dados.tributos[:2] == [
        ("PIS", "-0,61", "1,65", "0,00"),
        ("COFINS", "0,00", "7,60", "0,00"),
    ]
