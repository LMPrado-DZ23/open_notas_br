"""NFGás: IBS/CBS completo (gDif, gDevTrib, gRed, gTribRegular, gEstornoCred) pela rota real e no XSD oficial.

Fontes: MOC NFGas 1.00g Anexo I, G69 a G118 (pp. 11-18); NT 2026.002 v1.00 da NFGás §6 a §8 (pp. 7-11); NT 2026.004
v1.02 §3 (pp. 7-9). As contas são as do módulo comum (`app.rtc.regras`, coberto em `tests/test_rtc_regras.py`); aqui
o pedido de verdade, o XML no XSD e os totais.

Conta à mão do item 1 (base R$ 250,00): IBS UF 0,10 % com redução de 40 % = efetiva 0,06 %, R$ 0,15, diferido 50 % =
R$ 0,075, R$ 0,08 pelo par (NBR 5891), IBS UF R$ 0,07; CBS 0,90 % = R$ 2,25, diferido 10 % = R$ 0,225 (R$ 0,22) e
devolvido 20 % = R$ 0,45, CBS R$ 1,58. Item 2 (R$ 10,00) com tributação regular (cClassTrib 550020, alíquotas zero).
"""

from __future__ import annotations

import copy

import pytest
from lxml import etree

from tests import nfgas_comum as c
from tests.test_nfgas_rotas_v1 import NS, _pedido
from tests.verificacao_xmldsig import erros_xsd


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfgas(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


def _completo() -> dict:
    documento = c.documento()
    ibscbs = documento["det"][0]["imposto"]["IBSCBS"]
    g = ibscbs["gIBSCBS"]
    g["gIBSUF"].update(
        gDif={"pDif_ppm": 500000, "vDif_cents": 8},
        gRed={"pRedAliq_ppm": 400000, "pAliqEfet_ppm": 600},
        vIBSUF_cents=7,
    )
    g["gIBSMun"]["gDevTrib"] = {"pDevTrib_ppm": 100000, "vDevTrib_cents": 0}
    g["vIBS_cents"] = 7
    g["gCBS"].update(
        gDif={"pDif_ppm": 100000, "vDif_cents": 22},
        gDevTrib={"pDevTrib_ppm": 200000, "vDevTrib_cents": 45},
        vCBS_cents=158,
    )
    ibscbs["gEstornoCred"] = {"vIBSEstCred_cents": 5, "vCBSEstCred_cents": 10}
    regular = copy.deepcopy(c.item())
    regular.pop("gTarif")
    regular["prod"].pop("gMedicao")
    regular["prod"].update({"xProd": "TAXA DE LIGACAO", "qFaturada_dec": "4", "vProd_cents": 1000})
    regular["imposto"] = {
        "orig": "0",
        "ICMS40": {"CST": "40"},
        "IBSCBS": {
            "CST": "550",
            "cClassTrib": "550020",
            "gIBSCBS": {
                "vBC_cents": 1000,
                "gIBSUF": {"pIBSUF_ppm": 0, "vIBSUF_cents": 0},
                "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
                "vIBS_cents": 0,
                "gCBS": {"pCBS_ppm": 0, "vCBS_cents": 0},
                "gTribRegular": {
                    "CSTReg": "000",
                    "cClassTribReg": "000001",
                    "pAliqEfetRegIBSUF_ppm": 1000,
                    "vTribRegIBSUF_cents": 1,
                    "pAliqEfetRegIBSMun_ppm": 0,
                    "vTribRegIBSMun_cents": 0,
                    "pAliqEfetRegCBS_ppm": 9000,
                    "vTribRegCBS_cents": 9,
                },
            },
        },
    }
    documento["det"].append(regular)
    total = documento["total"]
    total.update({"vProd_cents": 26000, "vNF_cents": 26000})
    total["IBSCBSTot"] = {
        "vBCIBSCBS_cents": 26000,
        "vIBSUF_cents": 7,
        "vIBSMun_cents": 0,
        "vIBS_cents": 7,
        "vCBS_cents": 158,
        "gIBSUF": {"vDif_cents": 8},
        "gCBS": {"vDif_cents": 22, "vDevTrib_cents": 45},
        "gEstornoCred": {"vIBSEstCred_cents": 5, "vCBSEstCred_cents": 10},
    }
    return documento


async def _gerar(cliente, tenant, documento, **extra):
    return await cliente.post(
        "/v1/nfgas", json=_pedido(documento=documento, **extra), headers=tenant["cabecalho"]
    )


def _filhos(no) -> list[str]:
    return [etree.QName(f).localname for f in no]


async def test_ibscbs_completo_sai_no_xsd_com_os_totais(cliente, tenant) -> None:
    resposta = await _gerar(cliente, tenant, _completo())

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS}infNFGas")
    item = inf.find(f"{NS}det/{NS}gNormal/{NS}imposto/{NS}IBSCBS")
    g = item.find(f"{NS}gIBSCBS")
    assert _filhos(g.find(f"{NS}gIBSUF")) == ["pIBSUF", "gDif", "gRed", "vIBSUF"]
    assert g.findtext(f"{NS}gIBSUF/{NS}gRed/{NS}pAliqEfet") == "0.06"
    assert _filhos(g.find(f"{NS}gCBS")) == ["pCBS", "gDif", "gDevTrib", "vCBS"]
    assert item.findtext(f"{NS}gEstornoCred/{NS}vCBSEstCred") == "0.10"
    regular = inf.findall(f"{NS}det")[1].find(f"{NS}gNormal/{NS}imposto/{NS}IBSCBS/{NS}gIBSCBS")
    assert regular.findtext(f"{NS}gTribRegular/{NS}vTribRegCBS") == "0.09"
    tot = inf.find(f"{NS}total/{NS}IBSCBSTot")
    assert tot.findtext(f"{NS}gIBS/{NS}gIBSUF/{NS}vDif") == "0.08"
    assert tot.findtext(f"{NS}gCBS/{NS}vDevTrib") == "0.45"
    assert tot.findtext(f"{NS}gEstornoCred/{NS}vIBSEstCred") == "0.05"
    assert tot.find(f"{NS}gTribSN") is None


async def test_homologacao_de_2026_aceita_a_aliquota_de_2027(cliente, tenant) -> None:
    documento = c.documento()
    g = documento["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]
    g["gIBSUF"].update(pIBSUF_ppm=500, vIBSUF_cents=12)
    g["gIBSMun"].update(pIBSMun_ppm=500, vIBSMun_cents=12)
    g["vIBS_cents"] = 24
    documento["total"]["IBSCBSTot"].update(vIBSUF_cents=12, vIBSMun_cents=12, vIBS_cents=24)

    resposta = await _gerar(cliente, tenant, documento)

    assert resposta.status_code == 200, resposta.text


def _g(d: dict) -> dict:
    return d["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]


def _sem_diferimento_total(d: dict) -> None:
    d["total"]["IBSCBSTot"]["gCBS"].pop("vDif_cents")


def _sem_estorno_total(d: dict) -> None:
    d["total"]["IBSCBSTot"].pop("gEstornoCred")


def _estorno_sem_item(d: dict) -> None:
    d["det"][0]["imposto"]["IBSCBS"].pop("gEstornoCred")


def _diferimento_errado(d: dict) -> None:
    _g(d)["gCBS"]["gDif"]["vDif_cents"] = 23
    _g(d)["gCBS"]["vCBS_cents"] = 157
    d["total"]["IBSCBSTot"].update(vCBS_cents=157)
    d["total"]["IBSCBSTot"]["gCBS"]["vDif_cents"] = 23


def _sem_percentual_devolvido(d: dict) -> None:
    _g(d)["gCBS"]["gDevTrib"].pop("pDevTrib_ppm")


def _classificacao_inexistente(d: dict) -> None:
    d["det"][0]["imposto"]["IBSCBS"].update(CST="999", cClassTrib="999999")


RECUSAS = [
    pytest.param(_sem_diferimento_total, "IBSCBSTot.gCBS.vDif_cents", id="total-vdif"),
    pytest.param(
        _sem_estorno_total, "IBSCBSTot.gEstornoCred.vIBSEstCred_cents", id="total-estorno"
    ),
    pytest.param(
        _estorno_sem_item, "IBSCBSTot.gEstornoCred.vCBSEstCred_cents", id="estorno-a-mais"
    ),
    pytest.param(_diferimento_errado, "G105 (rejeição 329", id="g105"),
    pytest.param(_sem_percentual_devolvido, "rejeição 1044", id="nt-1044"),
    pytest.param(_classificacao_inexistente, "G69 (rejeição 312", id="g69"),
]


@pytest.mark.parametrize(("mudar", "trecho"), RECUSAS)
async def test_recusado_antes_de_numerar(cliente, tenant, mudar, trecho) -> None:
    documento = _completo()
    mudar(documento)

    recusado = await _gerar(cliente, tenant, documento)

    assert recusado.status_code == 422, recusado.text
    assert trecho in recusado.text
    aceito = await _gerar(cliente, tenant, c.documento())
    assert etree.fromstring(aceito.content).find(f"{NS}infNFGas/{NS}ide/{NS}nNF").text == "1"


async def test_suframa_do_emitente_fora_da_area_incentivada(cliente, tenant) -> None:
    recusado = await _gerar(
        cliente, tenant, c.documento(), emitente=c.emitente(ISUFEmit="123456789")
    )

    assert recusado.status_code == 422, recusado.text
    assert "rejeição 1015" in recusado.text


async def test_gtribsn_nao_existe_na_nfgas(cliente, tenant) -> None:
    documento = c.documento()
    documento["det"][0]["imposto"]["IBSCBS"]["gTribSN"] = {
        "gCBSSN": {"pCBSSN_ppm": 1000, "vCBSSN_cents": 25}
    }

    recusado = await _gerar(cliente, tenant, documento)

    assert recusado.status_code == 422, recusado.text
    assert "gTribSN" in recusado.text


async def test_cbs_zero_em_manaus_com_galczfmcbs_doacao_e_item_sem_gibscbs(cliente, tenant) -> None:
    """NT 2026.002 §8: emitente com SUFRAMA em Manaus, fato gerador em Manaus, CBS zero com a efetiva de referência."""
    manaus = {"cMun": "1302603", "UF": "AM", "CEP": "69005070"}
    emitente = c.emitente(ISUFEmit="123456789")
    emitente["enderEmit"].update(manaus)
    documento = c.documento()
    documento["ide"]["cMunFG"] = "1302603"
    ibscbs = documento["det"][0]["imposto"]["IBSCBS"]
    ibscbs["indDoacao"] = "1"
    ibscbs["gIBSCBS"]["gCBS"] = {
        "pCBS_ppm": 0,
        "gALCZFMCBS": {"pAliqEfetRegCBS_ppm": 9000, "vTribRegCBS_cents": 225},
        "vCBS_cents": 0,
    }
    imune = copy.deepcopy(c.item())
    imune.pop("gTarif")
    imune["prod"].pop("gMedicao")
    imune["prod"].update({"qFaturada_dec": "4", "vProd_cents": 1000})
    imune["imposto"] = {
        "orig": "0",
        "ICMS40": {"CST": "40"},
        "IBSCBS": {"CST": "410", "cClassTrib": "410999"},
    }
    documento["det"].append(imune)
    documento["total"].update({"vProd_cents": 26000, "vNF_cents": 26000})
    documento["total"]["IBSCBSTot"]["vCBS_cents"] = 0

    resposta = await _gerar(cliente, tenant, documento, emitente=emitente)

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS}infNFGas")
    item = inf.find(f"{NS}det/{NS}gNormal/{NS}imposto/{NS}IBSCBS")
    assert item.findtext(f"{NS}indDoacao") == "1"
    assert item.findtext(f"{NS}gIBSCBS/{NS}gCBS/{NS}gALCZFMCBS/{NS}vTribRegCBS") == "2.25"
    sem_grupo = inf.findall(f"{NS}det")[1].find(f"{NS}gNormal/{NS}imposto/{NS}IBSCBS")
    assert _filhos(sem_grupo) == ["CST", "cClassTrib"]
    assert inf.findtext(f"{NS}emit/{NS}ISUFEmit") == "123456789"


def test_devolucao_sem_percentual_sai_como_o_xsd_permite() -> None:
    """O XSD aceita `gDevTrib` sem `pDevTrib`; quem o exige é a NT 2026.002 (1040), conferida antes de escrever."""
    from app.dfe_servicos.ibscbs import IbsCbsIn, escrever_item

    ibscbs = IbsCbsIn.model_validate(
        {
            "CST": "000",
            "cClassTrib": "000001",
            "gIBSCBS": {
                "vBC_cents": 100,
                "gIBSUF": {"pIBSUF_ppm": 0, "vIBSUF_cents": 0},
                "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
                "vIBS_cents": 0,
                "gCBS": {"pCBS_ppm": 0, "gDevTrib": {"vDevTrib_cents": 0}, "vCBS_cents": 0},
            },
        }
    )
    imposto = etree.Element("imposto")

    escrever_item(imposto, ibscbs)

    assert _filhos(imposto.find("IBSCBS/gIBSCBS/gCBS/gDevTrib")) == ["vDevTrib"]


def test_composicao_da_compra_governamental_sai_na_ordem_do_tcibs() -> None:
    """`gTribCompraGov` vem depois de `gTribRegular` no `TCIBS`; a regra que o exige com `gCompraGov` é do pedido."""
    from app.dfe_servicos.ibscbs import IbsCbsIn, escrever_item

    ibscbs = IbsCbsIn.model_validate(
        {
            "CST": "000",
            "cClassTrib": "000001",
            "gIBSCBS": {
                "vBC_cents": 100,
                "gIBSUF": {"pIBSUF_ppm": 0, "vIBSUF_cents": 0},
                "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
                "vIBS_cents": 0,
                "gCBS": {"pCBS_ppm": 0, "vCBS_cents": 0},
                "gTribCompraGov": {
                    "pAliqIBSUF_ppm": 1000,
                    "vTribIBSUF_cents": 0,
                    "pAliqIBSMun_ppm": 0,
                    "vTribIBSMun_cents": 0,
                    "pAliqCBS_ppm": 9000,
                    "vTribCBS_cents": 1,
                },
            },
        }
    )
    imposto = etree.Element("imposto")

    escrever_item(imposto, ibscbs)

    assert _filhos(imposto.find("IBSCBS/gIBSCBS/gTribCompraGov")) == [
        "pAliqIBSUF",
        "vTribIBSUF",
        "pAliqIBSMun",
        "vTribIBSMun",
        "pAliqCBS",
        "vTribCBS",
    ]
