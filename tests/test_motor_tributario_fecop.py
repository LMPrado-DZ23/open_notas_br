"""FECOP é o FCP do leiaute: mesmo fundo, mesmo grupo, mesma rota. A decisão tem fonte, não analogia.

| Elo | Fonte versionada | O que o texto diz |
|---|---|---|
| fundo | EC 31/2000 (ADCT, art. 82) | os Estados instituem "Fundos de Combate à Pobreza"; §1º: adicional de até dois pontos na alíquota do ICMS |
| nome no Ceará | LC CE 76/2009 e 148/2014 (alteram a LC CE 37/2003) | "Fundo Estadual de Combate à Pobreza - FECOP" (com travessão no original), "conforme disposto no art. 82 do ADCT" |
| leiaute | NT 2016.002 v1.61 | vFCP é o "Valor do ICMS relativo ao Fundo de Combate à Pobreza (FCP)"; pICMS é sem o FCP |

Logo o FECOP sai pelos campos do FCP (pFCP, vFCP; pFCPST, vFCPST; pFCPUFDest, vFCPUFDest) em todos os regimes
em que o FCP sai: Lucro Presumido e Real (FCP próprio, ST e destino), Simples (FCP-ST) e MEI (FCP do destino na
entrada). O percentual continua sendo da lei da UF, informado pelo chamador.
"""

from __future__ import annotations

import html
import re
from pathlib import Path

import pytest
from app.tributario import regimes
from pypdf import PdfReader

from tests.test_motor_tributario_regimes import _calcular, _linhas

RAIZ = Path(__file__).resolve().parent.parent


def _pdf(fonte: regimes.Fonte) -> str:
    return " ".join(
        " ".join((p.extract_text() or "").split()) for p in PdfReader(RAIZ / fonte.arquivo).pages
    )


def test_ec_31_cria_os_fundos_e_o_adicional_de_icms() -> None:
    bruto = (RAIZ / regimes.EC31.arquivo).read_bytes().decode("cp1252", errors="replace")
    texto = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", bruto)).split())
    assert (
        "Os Estados, o Distrito Federal e os Municípios devem instituir Fundos de Combate à Pobreza"
        in texto
    )
    assert (
        "poderá ser criado adicional de até dois pontos percentuais na alíquota do Imposto sobre"
        in texto
    )


def test_lei_do_ceara_chama_de_fecop_o_fundo_do_art_82() -> None:
    texto = _pdf(regimes.CE_LCP76)
    assert "Fundo Estadual de Combate à Pobreza \u2013 FECOP" in texto
    assert (
        "conforme disposto no art. 82 do Ato das Disposições Constitucionais Transitórias" in texto
    )
    assert "nos termos da Emenda Constitucional Federal Nº 31" in _pdf(regimes.CE_LCP148)


def test_leiaute_tem_um_grupo_unico_de_fundo_de_combate_a_pobreza() -> None:
    texto = _pdf(regimes.NT_2016_002)
    assert "Valor do ICMS relativo ao Fundo de Combate à Pobreza (FCP)" in texto
    assert "Alíquota do ICMS sem o FCP" in texto


async def test_fecop_do_ceara_no_lucro_real_pelo_grupo_fcp(cliente, tenant_pronto) -> None:
    """Venda interna no Ceará, Lucro Real: ICMS 18% de 1.000,00 = 180,00; FECOP (FCP) 2% = 20,00, no pFCP/vFCP."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "lucro_real",
            "tributos": ["ICMS", "FCP"],
            "operacao": {"valor_produto": "1000.00"},
            "icms": {"origem": "0", "aliquota": "18"},
            "fcp": {"aliquota": "2"},
        },
    )
    fcp = _linhas(corpo)["FCP"]
    assert fcp["valor"] == "20.00"
    assert "FECOP" in fcp["fundamento"] and "ADCT, art. 82" in fcp["fundamento"]
    assert {f["arquivo"] for f in fcp["fontes"]} >= {
        regimes.EC31.arquivo,
        regimes.NT_2016_002.arquivo,
    }
    assert (corpo["grupos_nfe"]["ICMS"]["pFCP_ppm"], corpo["grupos_nfe"]["ICMS"]["vFCP_cents"]) == (
        20000,
        2000,
    )


@pytest.mark.parametrize("regime", ["lucro_presumido", "lucro_real"])
async def test_fecop_na_st_do_regular(cliente, tenant_pronto, regime) -> None:
    """ST: 100,00 x 1,30 = 130,00 x 18% = 23,40 - ICMS 18,00 = 5,40; FECOP-ST 2% de 130,00 = 2,60."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": regime,
            "tributos": ["ICMS", "ICMS_ST", "FCP"],
            "operacao": {"valor_produto": "100.00"},
            "icms": {"origem": "0", "aliquota": "18"},
            "icms_st": {"mva": "30", "aliquota_interna_destino": "18"},
            "fcp": {"aliquota": "0", "aliquota_st": "2"},
        },
    )
    linhas = _linhas(corpo)
    assert (linhas["ICMS_ST"]["valor"], linhas["FCP_ST"]["valor"]) == ("5.40", "2.60")
    assert regimes.EC31.arquivo in {f["arquivo"] for f in linhas["FCP_ST"]["fontes"]}


async def test_fecop_st_do_substituto_do_simples(cliente, tenant_pronto) -> None:
    """Simples: 200,00 x 1,40 = 280,00 x 18% = 50,40 - dedução 36,00 = 14,40; FECOP-ST 2% de 280,00 = 5,60."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "simples_nacional",
            "tributos": ["ICMS_ST", "FCP"],
            "operacao": {"valor_produto": "200.00"},
            "icms": {"origem": "0", "aliquota": "18"},
            "icms_st": {"mva": "40", "aliquota_interna_destino": "18"},
            "fcp": {"aliquota_st": "2"},
            "simples": {"permite_credito": False},
        },
    )
    assert _linhas(corpo)["FCP_ST"]["valor"] == "5.60"
    assert corpo["grupos_nfe"]["ICMS"]["vFCPST_cents"] == 560


async def test_fecop_do_destino_na_entrada_do_mei(cliente, tenant_pronto) -> None:
    """MEI no Ceará compra de outra UF a 12%: 100,00 x 18% = 18,00 - 12,00 = 6,00; FECOP 2% = 2,00."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "mei",
            "tributos": ["DIFAL"],
            "operacao": {"valor_produto": "100.00"},
            "icms": {"origem": "0", "aliquota": "12"},
            "difal": {
                "hipotese": "entrada_de_outra_uf",
                "metodo": "base_unica",
                "aliquota_interna_destino": "18",
                "aliquota_fcp_destino": "2",
            },
        },
    )
    linhas = _linhas(corpo)
    assert (linhas["DIFAL"]["valor"], linhas["FCP_UF_DESTINO"]["valor"]) == ("6.00", "2.00")
    assert "FECOP" in linhas["FCP_UF_DESTINO"]["fundamento"]
