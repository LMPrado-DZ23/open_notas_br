"""NFGás bloco (a): ICMS10, 20, 51, 60, 70 e `gICMSPrevistoPagtoAntecip`, pela rota real e no XSD oficial.

O cliente declara base, alíquota e valor. O motor confere `vICMS = vBC x pICMS` onde o Anexo I manda (G61 para o CST
00, 10, 20 e 70, G62 para o 90, p. 11) e monta os campos na ordem do XSD; no 51, no 60 e no ST não há regra G de
cálculo, então só a estrutura é conferida (sequências opcionais inteiras, escolha do 60). `gICMSPrevistoPagtoAntecip`
vai com `tpPagAnt` 1 ou 2 e só com ele (NT 2026.004 v1.02, pp. 5-6, rejeições 1051 a 1053).
"""

from __future__ import annotations

import copy

import pytest
from lxml import etree

from tests import nfgas_comum as c
from tests.test_nfgas_rotas_v1 import NS, _icms, _pedido
from tests.verificacao_xmldsig import erros_xsd

BASE = {"vBC_cents": 25000, "pICMS_ppm": 170000, "vICMS_cents": 4250}
ST = {
    "modBCST": "0",
    "pMVAST_ppm": 400000,
    "vBCST_cents": 35000,
    "pICMSST_ppm": 170000,
    "vICMSST_cents": 5950,
}
CASOS = {
    "icms10": (
        {
            "orig": "0",
            "ICMS10": {
                "CST": "10",
                "modBC": "0",
                **BASE,
                "pFCP_ppm": 20000,
                "vFCP_cents": 500,
                **ST,
                "pFCPST_ppm": 20000,
                "vFCPST_cents": 700,
            },
        },
        {
            "vBC_cents": 25000,
            "vICMS_cents": 4250,
            "vFCP_cents": 500,
            "vBCST_cents": 35000,
            "vST_cents": 5950,
            "vFCPST_cents": 700,
        },
        (
            "CST",
            "modBC",
            "vBC",
            "pICMS",
            "vICMS",
            "pFCP",
            "vFCP",
            "modBCST",
            "pMVAST",
            "vBCST",
            "pICMSST",
            "vICMSST",
            "pFCPST",
            "vFCPST",
        ),
    ),
    "icms10-minimo": (
        {
            "orig": "0",
            "ICMS10": {
                "CST": "10",
                "modBC": "1",
                **BASE,
                "modBCST": "2",
                "vBCST_cents": 35000,
                "pICMSST_ppm": 170000,
                "vICMSST_cents": 5950,
            },
        },
        {"vBC_cents": 25000, "vICMS_cents": 4250, "vBCST_cents": 35000, "vST_cents": 5950},
        ("CST", "modBC", "vBC", "pICMS", "vICMS", "modBCST", "vBCST", "pICMSST", "vICMSST"),
    ),
    "icms20": (
        {
            "orig": "0",
            "ICMS20": {
                "CST": "20",
                "pRedBC_ppm": 100000,
                **BASE,
                "vICMSDeson_cents": 100,
                "cBenef": "RS123456",
                "pFCP_ppm": 20000,
                "vFCP_cents": 500,
            },
        },
        {"vBC_cents": 25000, "vICMS_cents": 4250, "vICMSDeson_cents": 100, "vFCP_cents": 500},
        ("CST", "pRedBC", "vBC", "pICMS", "vICMS", "vICMSDeson", "cBenef", "pFCP", "vFCP"),
    ),
    "icms20-minimo": (
        {"orig": "0", "ICMS20": {"CST": "20", "pRedBC_ppm": 0, **BASE}},
        {"vBC_cents": 25000, "vICMS_cents": 4250},
        ("CST", "pRedBC", "vBC", "pICMS", "vICMS"),
    ),
    "icms51": (
        {
            "orig": "0",
            "ICMS51": {
                "CST": "51",
                **BASE,
                "pDif_ppm": 500000,
                "vICMSOp_cents": 8500,
                "vICMSDif_cents": 4250,
                "cBenef": "RS123456",
            },
        },
        {"vBC_cents": 25000, "vICMS_cents": 4250},
        ("CST", "vBC", "pICMS", "vICMS", "pDif", "vICMSOp", "vICMSDif", "cBenef"),
    ),
    "icms60-st-retido": (
        {
            "orig": "0",
            "ICMS60": {
                "CST": "60",
                "vBCSTRet_cents": 25000,
                "pICMSSTRet_ppm": 170000,
                "vICMSSubstituto_cents": 100,
                "vICMSSTRet_cents": 4250,
                "vBCFCPSTRet_cents": 25000,
                "pFCPSTRet_ppm": 20000,
                "vFCPSTRet_cents": 500,
                "vICMSDeson_cents": 10,
                "cBenef": "RS123456",
            },
        },
        {"vICMSDeson_cents": 10},
        (
            "CST",
            "vBCSTRet",
            "pICMSSTRet",
            "vICMSSubstituto",
            "vICMSSTRet",
            "vBCFCPSTRet",
            "pFCPSTRet",
            "vFCPSTRet",
            "vICMSDeson",
            "cBenef",
        ),
    ),
    "icms60-efetivo": (
        {
            "orig": "0",
            "ICMS60": {
                "CST": "60",
                "pRedBCEfet_ppm": 100000,
                "vBCEfet_cents": 22500,
                "pICMSEfet_ppm": 170000,
                "vICMSEfet_cents": 3825,
            },
        },
        {},
        ("CST", "pRedBCEfet", "vBCEfet", "pICMSEfet", "vICMSEfet"),
    ),
    "icms70": (
        {
            "orig": "0",
            "ICMS70": {
                "CST": "70",
                "modBC": "0",
                "pRedBC_ppm": 100000,
                **BASE,
                "vBCFCP_cents": 20000,
                "pFCP_ppm": 20000,
                "vFCP_cents": 400,
                **ST,
                "pRedBCST_ppm": 50000,
                "vBCFCPST_cents": 35000,
                "pFCPST_ppm": 20000,
                "vFCPST_cents": 700,
                "vICMSDeson_cents": 100,
                "motDesICMS": "9",
                "indDeduzDeson": "1",
                "vICMSSTDeson_cents": 50,
                "motDesICMSST": "3",
            },
        },
        {
            "vBC_cents": 25000,
            "vICMS_cents": 4250,
            "vFCP_cents": 400,
            "vBCST_cents": 35000,
            "vST_cents": 5950,
            "vFCPST_cents": 700,
            "vICMSDeson_cents": 100,
        },
        (
            "CST",
            "modBC",
            "pRedBC",
            "vBC",
            "pICMS",
            "vICMS",
            "vBCFCP",
            "pFCP",
            "vFCP",
            "modBCST",
            "pMVAST",
            "pRedBCST",
            "vBCST",
            "pICMSST",
            "vICMSST",
            "vBCFCPST",
            "pFCPST",
            "vFCPST",
            "vICMSDeson",
            "motDesICMS",
            "indDeduzDeson",
            "vICMSSTDeson",
            "motDesICMSST",
        ),
    ),
    "icms70-minimo": (
        {
            "orig": "0",
            "ICMS70": {
                "CST": "70",
                "modBC": "0",
                "pRedBC_ppm": 0,
                **BASE,
                "modBCST": "0",
                "vBCST_cents": 0,
                "pICMSST_ppm": 0,
                "vICMSST_cents": 0,
            },
        },
        {"vBC_cents": 25000, "vICMS_cents": 4250},
        (
            "CST",
            "modBC",
            "pRedBC",
            "vBC",
            "pICMS",
            "vICMS",
            "modBCST",
            "vBCST",
            "pICMSST",
            "vICMSST",
        ),
    ),
}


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


def _tpag(documento: dict, valor: str | None) -> dict:
    if valor is not None:
        documento["ide"]["tpPagAnt"] = valor
    return documento


@pytest.mark.parametrize("caso", CASOS)
async def test_cada_grupo_de_icms_sai_na_ordem_do_xsd_com_os_totais_do_st(
    cliente,
    tenant,
    caso,
) -> None:
    imposto, totais, tags = CASOS[caso]
    documento = _icms(c.documento(), imposto, **totais)

    resposta = await cliente.post(
        "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    raiz = etree.fromstring(resposta.content).find(f"{NS}infNFGas")
    grupo = next(
        g
        for g in raiz.find(f"{NS}det/{NS}gNormal/{NS}imposto")
        if etree.QName(g).localname.startswith("ICMS")
    )
    assert tuple(etree.QName(f).localname for f in grupo) == tags
    total = raiz.find(f"{NS}total/{NS}ICMSTot")
    esperado = {
        tag: f"{totais.get(f'{tag}_cents', 0) / 100:.2f}"
        for tag in ("vBC", "vICMS", "vICMSDeson", "vFCP", "vBCST", "vST", "vFCPST")
    }
    assert {tag: total.findtext(f"{NS}{tag}") for tag in esperado} == esperado


async def test_icms_previsto_do_pagamento_antecipado_vai_com_tppagant(cliente, tenant) -> None:
    documento = _tpag(
        _icms(
            c.documento(), {"orig": "0", "gICMSPrevistoPagtoAntecip": {"vICMSPrevisto_cents": 4250}}
        ),
        "1",
    )
    documento["det"][0]["prod"].pop("CFOP", None)
    documento["det"][0]["prod"]["CFOP"] = "5352"
    # NT 2026.002 §9, regra 003 (1028): no tpPagAnt 1 o cClass é de serviço não continuado (0210103, tipo 2).
    documento["det"][0]["prod"]["cClass"] = "0210103"

    resposta = await cliente.post(
        "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    raiz = etree.fromstring(resposta.content).find(f"{NS}infNFGas")
    assert raiz.findtext(f"{NS}ide/{NS}tpPagAnt") == "1"
    imposto = raiz.find(f"{NS}det/{NS}gNormal/{NS}imposto")
    assert imposto.findtext(f"{NS}gICMSPrevistoPagtoAntecip/{NS}vICMSPrevisto") == "42.50"
    assert [etree.QName(f).localname for f in imposto][:2] == ["orig", "gICMSPrevistoPagtoAntecip"]


def _vicms_errado(grupo: str):
    def mudar(documento: dict) -> dict:
        imposto, totais, _ = copy.deepcopy(CASOS[grupo])
        documento = _icms(documento, imposto, **totais)
        item = documento["det"][0]["imposto"][next(k for k in imposto if k.startswith("ICMS"))]
        item["vICMS_cents"] = 4251
        return documento

    return mudar


RECUSAS = [
    pytest.param(_vicms_errado("icms10"), "TRIBUTO_INCONSISTENTE", "G61", id="g61-icms10"),
    pytest.param(_vicms_errado("icms20"), "TRIBUTO_INCONSISTENTE", "G61", id="g61-icms20"),
    pytest.param(_vicms_errado("icms70"), "TRIBUTO_INCONSISTENTE", "G61", id="g61-icms70"),
    pytest.param(
        lambda d: _icms(d, CASOS["icms10"][0], **{**CASOS["icms10"][1], "vST_cents": 1}),
        "TOTAL_DIVERGENTE",
        "ICMSTot.vST_cents",
        id="total-st",
    ),
    pytest.param(
        lambda d: _icms(d, CASOS["icms10"][0], **{**CASOS["icms10"][1], "vBCST_cents": 1}),
        "TOTAL_DIVERGENTE",
        "ICMSTot.vBCST_cents",
        id="total-bc-st",
    ),
    pytest.param(
        lambda d: _icms(d, CASOS["icms10"][0], **{**CASOS["icms10"][1], "vFCPST_cents": 1}),
        "TOTAL_DIVERGENTE",
        "ICMSTot.vFCPST_cents",
        id="total-fcp-st",
    ),
    pytest.param(
        lambda d: _icms(
            _em_2027(d), {"orig": "0", "gICMSPrevistoPagtoAntecip": {"vICMSPrevisto_cents": 0}}
        ),
        "REGRA_LEIAUTE",
        "só com tpPagAnt 1 ou 2",
        id="previsto-sem-tppagant",
    ),
    pytest.param(
        lambda d: _tpag(_em_2027(d), "2"),
        "REGRA_LEIAUTE",
        "obrigatório com tpPagAnt 1 ou 2",
        id="tppagant-sem-previsto",
    ),
    pytest.param(lambda d: _tpag(d, "3"), "REGRA_LEIAUTE", "rejeição 1027", id="tppagant-3"),
]

#: Primeiro dia das rejeições 1051 a 1053 em homologação (NT 2026.004 v1.02, p. 6); `/v1` gera em homologação.
HOMOLOGACAO_1053 = "2027-02-01T00:00:00-03:00"


def _em_2027(documento: dict) -> dict:
    """O pedido de teste com as alíquotas de IBS de 2027 (art. 344 da LC 214/25: 0,05 % + 0,05 %); a CBS de 2027
    depende da referência do Senado e o motor não a confere. Marca a emissão em `HOMOLOGACAO_1053`."""
    g = documento["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]
    g["gIBSUF"].update(pIBSUF_ppm=500, vIBSUF_cents=12)
    g["gIBSMun"].update(pIBSMun_ppm=500, vIBSMun_cents=12)
    g["vIBS_cents"] = 24
    documento["total"]["IBSCBSTot"].update(vIBSUF_cents=12, vIBSMun_cents=12, vIBS_cents=24)
    documento["_dhEmi"] = HOMOLOGACAO_1053
    return documento


def _pedido_de(documento: dict) -> dict:
    dh_emi = documento.pop("_dhEmi", c.DH_EMI)
    return _pedido(documento=documento, dhEmi=dh_emi)


@pytest.mark.parametrize(("mudar", "codigo", "trecho"), RECUSAS)
async def test_pedido_recusado_antes_de_numerar(cliente, tenant, mudar, codigo, trecho) -> None:
    documento = mudar(c.documento())

    recusado = await cliente.post(
        "/v1/nfgas", json=_pedido_de(documento), headers=tenant["cabecalho"]
    )

    assert recusado.status_code in (409, 422), recusado.text
    assert recusado.json()["codigo"] == codigo and trecho in recusado.text
    aceito = await cliente.post("/v1/nfgas", json=_pedido(), headers=tenant["cabecalho"])
    assert etree.fromstring(aceito.content).find(f"{NS}infNFGas/{NS}ide/{NS}nNF").text == "1"


@pytest.mark.parametrize(
    "documento",
    [
        pytest.param(
            lambda: _icms(
                c.documento(),
                {"orig": "0", "gICMSPrevistoPagtoAntecip": {"vICMSPrevisto_cents": 0}},
            ),
            id="previsto-sem-tppagant",
        ),
        pytest.param(lambda: _tpag(c.documento(), "2"), id="tppagant-sem-previsto"),
    ],
)
async def test_icms_previsto_antes_da_implantacao_nao_e_conferido(
    cliente, tenant, documento
) -> None:
    """Antes de 01/02/2027 (homologação) as rejeições 1051 a 1053 não existem: o pedido de 2026 passa."""
    resposta = await cliente.post(
        "/v1/nfgas", json=_pedido(documento=documento()), headers=tenant["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text


async def test_icms51_nao_tem_regra_g_de_calculo_e_a_estrutura_e_conferida(cliente, tenant) -> None:
    """O 51 fica fora de G61 e G62: vICMS diferente de vBC x pICMS passa pela rota; sem campo, o modelo recusa."""
    imposto, totais, _ = copy.deepcopy(CASOS["icms51"])
    imposto["ICMS51"]["vICMS_cents"] = 1
    documento = _icms(c.documento(), imposto, **{**totais, "vICMS_cents": 1})

    resposta = await cliente.post(
        "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    del imposto["ICMS51"]["pDif_ppm"]
    sem = await cliente.post(
        "/v1/nfgas",
        json=_pedido(documento=_icms(c.documento(), imposto, **totais)),
        headers=tenant["cabecalho"],
    )
    assert sem.status_code == 422 and "pDif_ppm" in sem.text


@pytest.mark.parametrize(
    ("campos", "trecho"),
    [
        ({"vBCSTRet_cents": 1}, "nunca os dois nem pela metade"),
        (
            {
                "vBCSTRet_cents": 1,
                "pICMSSTRet_ppm": 1,
                "vICMSSTRet_cents": 1,
                "vBCEfet_cents": 1,
            },
            "nunca os dois nem pela metade",
        ),
        (
            {
                "pRedBCEfet_ppm": 1,
                "vBCEfet_cents": 1,
                "pICMSEfet_ppm": 1,
                "vICMSEfet_cents": 1,
                "vICMSSubstituto_cents": 1,
            },
            "nunca os dois nem pela metade",
        ),
        (
            {"vBCSTRet_cents": 1, "pICMSSTRet_ppm": 1, "vICMSSTRet_cents": 1, "pFCPSTRet_ppm": 1},
            "vão juntos",
        ),
        (
            {"vBCSTRet_cents": 1, "pICMSSTRet_ppm": 1, "vICMSSTRet_cents": 1, "cBenef": "RS123456"},
            "vão juntos",
        ),
    ],
)
def test_icms60_escolha_do_xsd_e_sequencias(campos: dict, trecho: str) -> None:
    from app.nfgas.pedido import Icms60NFGasIn
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match=trecho):
        Icms60NFGasIn.model_validate({"CST": "60", **campos})


@pytest.mark.parametrize(
    ("modelo", "campos"),
    [
        ("Icms10In", {**CASOS["icms10"][0]["ICMS10"], "vFCP_cents": None}),
        ("Icms10In", {**CASOS["icms10"][0]["ICMS10"], "vFCPST_cents": None}),
        ("Icms20NFGasIn", {**CASOS["icms20"][0]["ICMS20"], "cBenef": None}),
        ("Icms20NFGasIn", {**CASOS["icms20"][0]["ICMS20"], "vFCP_cents": None}),
        ("Icms70In", {**CASOS["icms70"][0]["ICMS70"], "vBCFCP_cents": None}),
        ("Icms70In", {**CASOS["icms70"][0]["ICMS70"], "vFCPST_cents": None}),
        ("Icms70In", {**CASOS["icms70"][0]["ICMS70"], "motDesICMS": None}),
        ("Icms70In", {**CASOS["icms70"][0]["ICMS70"], "motDesICMSST": None}),
        (
            "Icms70In",
            {**CASOS["icms70"][0]["ICMS70"], "vICMSDeson_cents": None, "motDesICMS": None},
        ),
    ],
)
def test_sequencias_opcionais_do_10_do_20_e_do_70_vao_inteiras(modelo: str, campos: dict) -> None:
    from app.nfgas import pedido
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match=r"vão juntos|só vai com"):
        getattr(pedido, modelo).model_validate(campos)


async def test_orig_fica_no_imposto_antes_do_grupo_de_icms_e_nao_dentro_dele(
    cliente, tenant
) -> None:
    """`TImp` do XSD 1.02: `orig` é irmão do grupo de ICMS (sequência `orig` + escolha de grupo), nunca filho dele."""
    resposta = await cliente.post("/v1/nfgas", json=_pedido(), headers=tenant["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    raiz = etree.fromstring(resposta.content)
    imposto = raiz.find(f"{NS}infNFGas/{NS}det/{NS}gNormal/{NS}imposto")
    assert [etree.QName(f).localname for f in imposto][:2] == ["orig", "ICMS00"]
    assert imposto.find(f"{NS}ICMS00/{NS}orig") is None

    # Contraprova no XSD: com `orig` dentro do ICMS00 o documento deixa de ser válido.
    orig = imposto.find(f"{NS}orig")
    imposto.remove(orig)
    imposto.find(f"{NS}ICMS00").insert(0, orig)
    assert erros_xsd(etree.tostring(raiz), "nfgas-1.00/nfgas_v1.00.xsd") != []


@pytest.mark.parametrize("caso", ["icms10", "icms70"])
async def test_mva_acima_de_cem_por_cento_e_aceita(cliente, tenant, caso: str) -> None:
    """`pMVAST` é `TDec_0302a04Opc` (três inteiros): 120% é MVA comum, e não alíquota (revisão do PR #232)."""
    imposto, totais, _ = copy.deepcopy(CASOS[caso])
    imposto[caso.upper()]["pMVAST_ppm"] = 1_200_000

    resposta = await cliente.post(
        "/v1/nfgas",
        json=_pedido(documento=_icms(c.documento(), imposto, **totais)),
        headers=tenant["cabecalho"],
    )

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    assert etree.fromstring(resposta.content).find(f".//{NS}pMVAST").text == "120.00"
