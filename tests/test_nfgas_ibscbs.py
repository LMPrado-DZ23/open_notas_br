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
    """Item 1 (cClassTrib 000001) com devolução na CBS e no município; item 2 (410026, doação com estorno de crédito,
    CST 410 sem gIBSCBS): o que a tabela de cClassTrib da SVRS permite na NFGás."""
    documento = c.documento()
    g = documento["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]
    g["gIBSMun"]["gDevTrib"] = {"pDevTrib_ppm": 100000, "vDevTrib_cents": 0}
    g["gCBS"].update(gDevTrib={"pDevTrib_ppm": 200000, "vDevTrib_cents": 45}, vCBS_cents=180)
    doacao = copy.deepcopy(c.item())
    doacao.pop("gTarif")
    doacao["prod"].pop("gMedicao")
    doacao["prod"].update({"xProd": "DOACAO DE GAS", "qFaturada_dec": "4", "vProd_cents": 1000})
    doacao["imposto"] = {
        "orig": "0",
        "ICMS40": {"CST": "40"},
        "IBSCBS": {
            "CST": "410",
            "cClassTrib": "410026",
            "indDoacao": "1",
            "gEstornoCred": {"vIBSEstCred_cents": 5, "vCBSEstCred_cents": 10},
        },
    }
    documento["det"].append(doacao)
    total = documento["total"]
    total.update({"vProd_cents": 26000, "vNF_cents": 26000})
    total["IBSCBSTot"] = {
        "vBCIBSCBS_cents": 25000,
        "vIBSUF_cents": 25,
        "vIBSMun_cents": 0,
        "vIBS_cents": 25,
        "vCBS_cents": 180,
        "gCBS": {"vDevTrib_cents": 45},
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
    det = inf.findall(f"{NS}det")
    g = det[0].find(f"{NS}gNormal/{NS}imposto/{NS}IBSCBS/{NS}gIBSCBS")
    assert _filhos(g.find(f"{NS}gCBS")) == ["pCBS", "gDevTrib", "vCBS"]
    doacao = det[1].find(f"{NS}gNormal/{NS}imposto/{NS}IBSCBS")
    assert _filhos(doacao) == ["CST", "cClassTrib", "indDoacao", "gEstornoCred"]
    tot = inf.find(f"{NS}total/{NS}IBSCBSTot")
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


def _ibs(d: dict, n: int = 0) -> dict:
    return d["det"][n]["imposto"]["IBSCBS"]


def _sem_devolucao_total(d: dict) -> None:
    d["total"]["IBSCBSTot"]["gCBS"].pop("vDevTrib_cents")


def _sem_estorno_total(d: dict) -> None:
    d["total"]["IBSCBSTot"].pop("gEstornoCred")


def _estorno_sem_indicador(d: dict) -> None:
    _ibs(d)["gEstornoCred"] = {"vIBSEstCred_cents": 1, "vCBSEstCred_cents": 1}


def _estorno_ausente(d: dict) -> None:
    _ibs(d, 1).pop("gEstornoCred")


def _sem_percentual_devolvido(d: dict) -> None:
    _g(d)["gCBS"]["gDevTrib"].pop("pDevTrib_ppm")


def _reducao_no_cst_000(d: dict) -> None:
    _g(d)["gIBSUF"]["gRed"] = {"pRedAliq_ppm": 0, "pAliqEfet_ppm": 1000}


def _diferimento_no_cst_000(d: dict) -> None:
    _g(d)["gIBSUF"].update(gDif={"pDif_ppm": 1000000, "vDif_cents": 25}, vIBSUF_cents=0)
    _g(d)["vIBS_cents"] = 0


def _classificacao_so_da_nfag(d: dict) -> None:
    _ibs(d, 1)["cClassTrib"] = "410005"


def _doacao_vedada(d: dict) -> None:
    _ibs(d, 1).update(cClassTrib="410001")
    _ibs(d, 1).pop("gEstornoCred")


def _doacao_ausente(d: dict) -> None:
    _ibs(d, 1).pop("indDoacao")


def _gibscbs_no_cst_410(d: dict) -> None:
    _ibs(d, 1)["gIBSCBS"] = copy.deepcopy(_g(c.documento()))


def _classificacao_inexistente(d: dict) -> None:
    _ibs(d).update(CST="999", cClassTrib="999999")


RECUSAS = [
    pytest.param(_sem_devolucao_total, "IBSCBSTot.gCBS.vDevTrib_cents", id="total-vdevtrib"),
    pytest.param(
        _sem_estorno_total, "IBSCBSTot.gEstornoCred.vIBSEstCred_cents", id="total-estorno"
    ),
    pytest.param(_estorno_sem_indicador, "(rejeição 303, p. 18)", id="303"),
    pytest.param(_estorno_ausente, "(rejeição 304, p. 18)", id="304"),
    pytest.param(_sem_percentual_devolvido, "rejeição 1044", id="nt-1044"),
    pytest.param(_reducao_no_cst_000, "G79 (rejeição 367", id="g79"),
    pytest.param(_diferimento_no_cst_000, "G81 (rejeição 368", id="g81"),
    pytest.param(_classificacao_so_da_nfag, "G71 (rejeição 388", id="g71"),
    pytest.param(_doacao_vedada, "rejeição 1056", id="1056"),
    pytest.param(_doacao_ausente, "rejeição 1057", id="1057"),
    pytest.param(_gibscbs_no_cst_410, "G72 (rejeição 314", id="g72"),
    pytest.param(_classificacao_inexistente, "G69 (rejeição 312", id="g69"),
    pytest.param(_classificacao_inexistente, "G68 (rejeição 311", id="g68"),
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
    # Grupo 021 (serviços cobráveis): cClass que permite a CBS zero em ZFM/ALC (tabela de cClass da NFGás).
    documento["det"][0]["prod"]["cClass"] = "0210101"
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
    from app.dfe_servicos.ibscbs import IbsCbsDfeIn, escrever_item

    ibscbs = IbsCbsDfeIn.model_validate(
        {
            "CST": "000",
            "cClassTrib": "000001",
            "gIBSCBS": {
                "vBC_cents": 100,
                "gIBSUF": {"pIBSUF_ppm": 0, "vIBSUF_cents": 0},
                "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
                "vIBS_cents": 0,
                "gCBS": {
                    "pCBS_ppm": 0,
                    "gDif": {"pDif_ppm": 0, "vDif_cents": 0},
                    "gDevTrib": {"vDevTrib_cents": 0},
                    "vCBS_cents": 0,
                },
            },
        }
    )
    imposto = etree.Element("imposto")

    escrever_item(imposto, ibscbs)

    assert _filhos(imposto.find("IBSCBS/gIBSCBS/gCBS/gDevTrib")) == ["vDevTrib"]
    assert _filhos(imposto.find("IBSCBS/gIBSCBS/gCBS")) == ["pCBS", "gDif", "gDevTrib", "vCBS"]


def test_tributacao_regular_sai_na_ordem_do_tcibs() -> None:
    """Nenhum cClassTrib da NFAg e da NFGás tem `IndTribRegular` hoje (tabela da SVRS); o escritor do módulo comum
    segue pronto para quando a tabela tiver (ou para o documento que o usar), na ordem do `TTribRegular`."""
    from app.dfe_servicos.ibscbs import IbsCbsDfeIn, escrever_item

    ibscbs = IbsCbsDfeIn.model_validate(
        {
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
        }
    )
    imposto = etree.Element("imposto")

    escrever_item(imposto, ibscbs)

    regular = imposto.find("IBSCBS/gIBSCBS/gTribRegular")
    assert _filhos(regular) == [
        "CSTReg",
        "cClassTribReg",
        "pAliqEfetRegIBSUF",
        "vTribRegIBSUF",
        "pAliqEfetRegIBSMun",
        "vTribRegIBSMun",
        "pAliqEfetRegCBS",
        "vTribRegCBS",
    ]
    assert regular.findtext("CSTReg") == "000" and regular.findtext("vTribRegCBS") == "0.09"


def test_composicao_da_compra_governamental_sai_na_ordem_do_tcibs() -> None:
    """`gTribCompraGov` vem depois de `gTribRegular` no `TCIBS`; a regra que o exige com `gCompraGov` é do pedido."""
    from app.dfe_servicos.ibscbs import IbsCbsDfeIn, escrever_item

    ibscbs = IbsCbsDfeIn.model_validate(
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
