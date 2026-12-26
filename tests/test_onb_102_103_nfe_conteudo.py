"""ONB-102 e ONB-103 pela rota: `POST /v2/{nfe|nfce}/documentos` até o XML autorizado na SEFAZ simulada.

Fontes: MOC 7.0, Anexo I, grupo Y (p. 124 e 125) e NT 2025.001 v1.03 (p. 10); NT 2026.006 v1.02 (grupo YC, p. 7 e 8);
NT 2026.008 v1.02 (p. 5 a 7); NT 2026.005 v1.01 (§2 e grupos C, I, UB e W03, p. 5 a 10); NT 2025.002-RTC v1.61.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta

import pytest
from app.contrato_v2.grupos import CobrIn, PagamentosVinculadosIn
from app.contrato_v2.pedido import PedidoV2In, converter, hash_canonico
from app.core.catalogo_erros import ErroDeCliente
from app.core.fiscal import FUSO_BRASILIA
from app.db.models.contrato_v2 import DocumentoV2
from app.nfe.validacao import validar_xsd
from app.rtc.simples import optante_ou_pendente, quebras_dos_grupos, regime_cabe
from lxml import etree
from pydantic import ValidationError
from sqlalchemy import select

from tests import nfe_conteudo_comum as c
from tests.contrato_v2_comum import cabecalho
from tests.test_nfe_emissao_servico import PEDIDO

NS = "{http://www.portalfiscal.inf.br/nfe}"
PAGAMENTO = {
    "nPag": 1,
    "idTransacao": "E2E1234567890",
    "tpMeioPgto": "17",
    "CNPJReceb": c.CNPJ_FORNECEDOR,
    "CNPJBasePSP": "11222333",
}
SN = {
    "gIBSSN": {"pIBSSN_ppm": 1000, "vIBSSN_cents": 10},
    "gCBSSN": {"pCBSSN_ppm": 9000, "vCBSSN_cents": 90},
}
TOTAL_SN = {"vIBSSN_cents": 10, "vCBSSN_cents": 90}


async def _emitir(cliente, tenant, corpo: dict, modelo: str):
    return await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )


async def _xml(cliente, tenant, corpo: dict, modelo: str) -> etree._Element:
    """Emite pela rota e devolve o `infNFe` gravado, conferido no XSD oficial."""
    corpo["referencia"] = uuid.uuid4().hex
    resposta = await _emitir(cliente, tenant, corpo, modelo)
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado"
    xml = await cliente.get(
        f"/v2/{modelo}/documentos/{corpo['referencia']}/xml", headers=tenant["cabecalho"]
    )
    assert xml.status_code == 200
    raiz = etree.fromstring(xml.content)
    nota = raiz if raiz.tag == f"{NS}NFe" else raiz.find(f"{NS}NFe")
    validar_xsd(etree.tostring(nota))
    return nota.find(f"{NS}infNFe")


async def _recusa(cliente, tenant, corpo: dict, modelo: str) -> dict:
    corpo["referencia"] = uuid.uuid4().hex
    resposta = await _emitir(cliente, tenant, corpo, modelo)
    assert resposta.status_code == 422, resposta.text
    return resposta.json()


def _t(raiz: etree._Element, caminho: str) -> str | None:
    return raiz.findtext("/".join(f"{NS}{p}" for p in caminho.split("/")))


def _tags(raiz: etree._Element, caminho: str) -> list[str]:
    grupo = raiz.find("/".join(f"{NS}{p}" for p in caminho.split("/")))
    return [] if grupo is None else [etree.QName(f).localname for f in grupo]


def _emitente(corpo: dict, **campos: str) -> dict:
    corpo["emitente"].update(campos)
    return corpo


def _erros(corpo: dict, modelo: str = "55") -> list[dict]:
    """Divergências do conversor (vazio: aceito)."""
    try:
        converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo)
    except ErroDeCliente as erro:
        return erro.extras["detalhes"]
    return []


# ------------------------------------------------------------------ ONB-102: cobrança (grupo Y)


def com_cobranca() -> dict:
    """`venda_interna` (vNF 135,00) a prazo: fatura de 135,00 em duas parcelas de 67,50."""
    corpo = c.venda_interna()
    corpo["pag"] = {"detPag": [{"indPag": "1", "tPag": "15", "vPag_cents": 13500}]}
    corpo["cobr"] = {
        "fat": {"nFat": "FAT-1", "vOrig_cents": 14000, "vDesc_cents": 500, "vLiq_cents": 13500},
        "dup": [
            {"nDup": "001", "dVenc": "2027-01-10", "vDup_cents": 6750},
            {"nDup": "002", "dVenc": "2027-02-10", "vDup_cents": 6750},
        ],
    }
    return corpo


async def test_onb_102_cobranca_vai_da_rota_ao_xml(cliente, tenant_pronto):
    inf = await _xml(cliente, tenant_pronto, com_cobranca(), "nfe")
    assert [f.text for f in inf.find(f"{NS}cobr/{NS}fat")] == ["FAT-1", "140.00", "5.00", "135.00"]
    assert [[f.text for f in d] for d in inf.findall(f"{NS}cobr/{NS}dup")] == [
        ["001", "2027-01-10", "67.50"],
        ["002", "2027-02-10", "67.50"],
    ]


def _fat(**campos: object) -> Callable[[dict], None]:
    def mudar(cobr: dict) -> None:
        for nome, valor in campos.items():
            if valor is None:
                cobr["fat"].pop(nome)
            else:
                cobr["fat"][nome] = valor

    return mudar


def _dup(n: int, **campos: object) -> Callable[[dict], None]:
    def mudar(cobr: dict) -> None:
        for nome, valor in campos.items():
            if valor is None:
                cobr["dup"][n].pop(nome)
            else:
                cobr["dup"][n][nome] = valor

    return mudar


def _uma(**campos: object) -> Callable[[dict], None]:
    def mudar(cobr: dict) -> None:
        cobr["dup"] = [{"nDup": "001", "dVenc": "2027-01-10", "vDup_cents": 13500, **campos}]

    return mudar


COBRANCA_RECUSADA = [
    pytest.param(lambda g: g.pop("fat"), "Y01-20 (905)", "cobr/fat", id="905-sem-fat"),
    pytest.param(_fat(nFat=None), "Y01-20 (905)", "cobr/fat/nFat", id="905-nfat"),
    pytest.param(_fat(vOrig_cents=None), "Y01-20 (905)", "cobr/fat/vOrig", id="905-vorig"),
    pytest.param(_fat(vLiq_cents=None), "Y01-20 (905)", "cobr/fat/vLiq", id="905-vliq"),
    pytest.param(
        _fat(vOrig_cents=100, vDesc_cents=101), "Y05-10 (901)", "cobr/fat/vDesc", id="901"
    ),
    pytest.param(_fat(vOrig_cents=14001), "Y06-10 (902)", "cobr/fat/vLiq", id="902"),
    pytest.param(_fat(vDesc_cents=None), "Y06-10 (902)", "cobr/fat/vLiq", id="902-sem-desconto"),
    pytest.param(_dup(0, nDup=None), "Y08-10 (852)", "cobr/dup[1]/nDup", id="852-ausente"),
    pytest.param(_dup(0, nDup="1"), "Y08-10 (852)", "cobr/dup[1]/nDup", id="852-um-algarismo"),
    pytest.param(_dup(1, nDup="003"), "Y08-10 (852)", "cobr/dup[2]/nDup", id="852-salto"),
    pytest.param(_dup(0, dVenc=None), "Y09-20 (900)", "cobr/dup[1]/dVenc", id="900-ausente"),
    pytest.param(
        _dup(0, dVenc="2026-12-09"), "Y09-20 (900)", "cobr/dup[1]/dVenc", id="900-antes-da-emissao"
    ),
    pytest.param(
        _dup(1, dVenc="2027-01-09"), "Y09-30 (850)", "cobr/dup[2]/dVenc", id="850-fora-de-ordem"
    ),
    pytest.param(_uma(dVenc="2026-12-10"), "Y09-40 (853)", "cobr/dup/dVenc", id="853-a-vista"),
    pytest.param(
        _dup(1, dVenc="2099-01-01"), "Y09-50 (797)", "cobr/dup[2]/dVenc", id="797-dez-anos"
    ),
    pytest.param(_dup(1, vDup_cents=6751), "Y10-10 (851)", "cobr/dup/vDup", id="851"),
]


@pytest.mark.parametrize(("mudar", "regra", "tag"), COBRANCA_RECUSADA)
async def test_onb_102_regra_do_grupo_y_recusa_pela_rota(cliente, tenant_pronto, mudar, regra, tag):
    corpo = com_cobranca()
    mudar(corpo["cobr"])
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    assert erro["codigo"] == "REGRA_LEIAUTE"
    assert [(d["tag"], regra in d["regra"]) for d in erro["detalhes"]] == [(tag, True)]


@pytest.mark.parametrize(
    "mudar",
    [
        pytest.param(lambda g: g.pop("dup"), id="so-fatura"),
        pytest.param(_uma(), id="uma-parcela-a-prazo"),
        pytest.param(_dup(0, dVenc="2026-12-10"), id="primeira-de-duas-no-dia-da-emissao"),
        pytest.param(_dup(0, dVenc="2027-02-10"), id="parcelas-no-mesmo-dia"),
        pytest.param(_fat(vOrig_cents=13500, vDesc_cents=None), id="sem-desconto"),
        pytest.param(_fat(vDesc_cents=14000, vLiq_cents=0), id="desconto-total"),
    ],
)
def test_onb_102_cobranca_no_limite_e_aceita(mudar):
    corpo = com_cobranca()
    mudar(corpo["cobr"])
    if corpo["cobr"]["fat"]["vLiq_cents"] == 0:
        corpo["cobr"].pop("dup")
    assert _erros(corpo) == []


@pytest.mark.parametrize(
    ("campo", "valor"), [("nDup", "1"), ("nDup", None), ("dVenc", "2026-12-09"), ("dVenc", None)]
)
def test_onb_102_recusa_da_parcela_mostra_o_que_recebeu(campo, valor):
    corpo = com_cobranca()
    _dup(0, **{campo: valor})(corpo["cobr"])
    [detalhe] = _erros(corpo)
    assert detalhe["recebido"] == valor


def test_onb_102_recusa_902_mostra_o_liquido_esperado():
    corpo = com_cobranca()
    _fat(vOrig_cents=14001)(corpo["cobr"])
    [detalhe] = _erros(corpo)
    assert (detalhe["recebido"], detalhe["esperado"]) == ("135.00", "135.01")


def test_onb_102_vencimento_a_dez_anos_da_data_atual():
    """797 conta da data atual, não da emissão: o décimo aniversário passa e o dia seguinte não."""
    hoje = datetime.now(FUSO_BRASILIA).date()
    limite = f"{hoje.year + 10}{hoje.isoformat()[4:]}"
    corpo = com_cobranca()
    corpo["cobr"]["dup"][1]["dVenc"] = limite if limite[5:] != "02-29" else f"{limite[:4]}-02-28"
    assert _erros(corpo) == []
    seguinte = hoje + timedelta(days=1)
    dia = seguinte.isoformat()[5:]
    corpo["cobr"]["dup"][1]["dVenc"] = f"{seguinte.year + 10}-{dia if dia != '02-29' else '03-01'}"
    assert [d["tag"] for d in _erros(corpo)] == ["cobr/dup[2]/dVenc"]


def test_onb_102_duplicata_de_valor_zero_e_recusada_pelo_xsd():
    corpo = com_cobranca()
    corpo["cobr"]["dup"][0]["vDup_cents"] = 0
    corpo["cobr"]["dup"][1]["vDup_cents"] = 13500
    assert [d["tag"] for d in _erros(corpo)] == ["cobr/dup[1]/vDup"]


async def test_onb_102_nfce_com_cobranca_e_recusada_760(cliente, tenant_pronto):
    corpo = c.nfce_pagamentos()
    corpo["cobr"] = com_cobranca()["cobr"]
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfce")
    assert [(d["tag"], "Y01-10 (760)" in d["regra"]) for d in erro["detalhes"]] == [("cobr", True)]


# ------------------------------------------------------------------ ONB-102: vinculação de pagamento (grupo YC)


@pytest.mark.parametrize(
    ("cenario", "modelo"), [("venda_interna", "nfe"), ("nfce_pagamentos", "nfce")]
)
async def test_onb_102_vinculacao_na_emissao_vai_da_rota_ao_xml(
    cliente, tenant_pronto, cenario, modelo
):
    corpo = c.CENARIOS[cenario][0]()
    segundo = {**PAGAMENTO, "nPag": 990, "idTransacao": "BOLETO 02", "tpMeioPgto": "15"}
    corpo["gPgtoVinc"] = {"gPgto": [PAGAMENTO, segundo]}
    inf = await _xml(cliente, tenant_pronto, corpo, modelo)
    pagamentos = inf.findall(f"{NS}gPgtoVinc/{NS}gPgto")
    assert [dict(p.attrib) for p in pagamentos] == [
        {"nPag": "1", "idTransacao": "E2E1234567890"},
        {"nPag": "990", "idTransacao": "BOLETO 02"},
    ]
    assert [[f.text for f in p] for p in pagamentos] == [
        ["17", c.CNPJ_FORNECEDOR, "11222333"],
        ["15", c.CNPJ_FORNECEDOR, "11222333"],
    ]


@pytest.mark.parametrize(
    ("segundo", "regra", "tag"),
    [
        ({"nPag": 1}, "YC03-10 (215): nPag repetido", "gPgtoVinc/gPgto[2]/@nPag"),
        (
            {"idTransacao": "E2E1234567890"},
            "YC04-20 (215): idTransacao repetido",
            "gPgtoVinc/gPgto[2]/@idTransacao",
        ),
        ({"tpMeioPgto": "01"}, "YC05-10 (1273) [nPag: 2]", "gPgtoVinc/gPgto[2]/tpMeioPgto"),
        (
            {"CNPJReceb": "11444777000162"},
            "YC06-10 (1274) [nPag: 2]",
            "gPgtoVinc/gPgto[2]/CNPJReceb",
        ),
    ],
    ids=["nPag-repetido", "idTransacao-repetido", "1273", "1274"],
)
async def test_onb_102_vinculacao_recusada_pela_rota(cliente, tenant_pronto, segundo, regra, tag):
    corpo = c.venda_interna()
    corpo["gPgtoVinc"] = {
        "gPgto": [PAGAMENTO, {**PAGAMENTO, "nPag": 2, "idTransacao": "PIX-2", **segundo}]
    }
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    assert erro["codigo"] == "REGRA_LEIAUTE"
    assert [(d["tag"], regra in d["regra"]) for d in erro["detalhes"]] == [(tag, True)]


def test_onb_102_limites_do_leiaute_em_cobranca_e_vinculacao():
    """XSD: `dup` até 120; `gPgto` até 99; `nPag` de 1 a 990; `idTransacao` de 2 a 35."""

    def pagamentos(n: int) -> dict:
        return {
            "gPgto": [{**PAGAMENTO, "nPag": i, "idTransacao": f"T{i}"} for i in range(1, n + 1)]
        }

    PagamentosVinculadosIn.model_validate(pagamentos(99))
    CobrIn.model_validate({"dup": [{"vDup_cents": 1}] * 120})
    for id_transacao in ("AB", "A" * 35):
        PagamentosVinculadosIn.model_validate(
            {"gPgto": [{**PAGAMENTO, "idTransacao": id_transacao}]}
        )
    with pytest.raises(ValidationError):
        CobrIn.model_validate({"dup": [{"vDup_cents": 1}] * 121})
    for recusado in (
        pagamentos(0),
        pagamentos(100),
        *({"gPgto": [{**PAGAMENTO, "nPag": n}]} for n in (0, 991)),
        *({"gPgto": [{**PAGAMENTO, "idTransacao": i}]} for i in ("A", "A" * 36)),
    ):
        with pytest.raises(ValidationError):
            PagamentosVinculadosIn.model_validate(recusado)


@pytest.mark.parametrize("codigo", ["15", "17", "18", "20", "23", "24"])
def test_onb_102_meio_de_pagamento_da_it_2026_001_e_aceito(codigo):
    corpo = c.venda_interna()
    corpo["gPgtoVinc"] = {"gPgto": [{**PAGAMENTO, "tpMeioPgto": codigo}]}
    assert _erros(corpo) == []


# ------------------------------------------------------------------ ONB-102: finalidades, transporte, infCpl


@pytest.mark.parametrize(
    ("cenario", "finalidade", "cfop"),
    [
        ("venda_interna", "1", "5102"),
        ("complementar", "2", "5102"),
        ("ajuste", "3", "5949"),
        ("devolucao", "4", "5202"),
    ],
)
async def test_onb_102_finalidade_1_a_4_pela_rota(
    cliente, tenant_pronto, cenario, finalidade, cfop
):
    corpo = c.CENARIOS[cenario][0]()
    referencias = [r["refNFe"] for r in corpo.get("NFref", [])]
    inf = await _xml(cliente, tenant_pronto, corpo, "nfe")
    assert _t(inf, "ide/finNFe") == finalidade
    assert _t(inf, "det/prod/CFOP") == cfop
    assert [r.text for r in inf.findall(f"{NS}ide/{NS}NFref/{NS}refNFe")] == referencias
    assert bool(referencias) is (finalidade != "1")
    if finalidade == "4":
        assert _t(inf, "det/impostoDevol/IPI/vIPIDevol") == "5.00"
        assert _t(inf, "total/ICMSTot/vIPIDevol") == "5.00"
    if finalidade in {"3", "4"}:
        assert _t(inf, "pag/detPag/tPag") == "90"


async def test_onb_102_transporte_volumes_e_infcpl_pela_rota(cliente, tenant_pronto):
    corpo = c.venda_interna()
    corpo["infCpl"] = "Pedido 123; entregar pela manhã."
    corpo["transp"]["veicTransp"] = {"placa": "ABC1D23", "UF": "GO"}
    corpo["transp"]["vol"].append(
        {"qVol": "1", "esp": "PALETE", "marca": "M", "nVol": "7", "lacres": [{"nLacre": "L1"}]}
    )
    inf = await _xml(cliente, tenant_pronto, corpo, "nfe")
    assert _t(inf, "infAdic/infCpl") == "Pedido 123; entregar pela manhã."
    assert _t(inf, "transp/modFrete") == "0"
    assert _t(inf, "transp/transporta/CNPJ") == c.CNPJ_FORNECEDOR
    assert _t(inf, "transp/veicTransp/placa") == "ABC1D23"
    volumes = inf.findall(f"{NS}transp/{NS}vol")
    assert [[f.text for f in v if len(f) == 0] for v in volumes] == [
        ["2", "CAIXA", "10.500", "11.000"],
        ["1", "PALETE", "M", "7"],
    ]
    assert _t(volumes[1], "lacres/nLacre") == "L1"


async def test_onb_102_infcpl_da_nfce_pela_rota(cliente, tenant_pronto):
    corpo = c.nfce_pagamentos()
    corpo["infCpl"] = "Volte sempre."
    inf = await _xml(cliente, tenant_pronto, corpo, "nfce")
    assert _t(inf, "infAdic/infCpl") == "Volte sempre."


# ------------------------------------------------------------------ ONB-103: valor líquido (NT 2026.008)


def com_liquido() -> dict:
    """`venda_interna` com o valor líquido dos dois itens: 2 x 45,1234567890 = 90,25 e 1 x 27,00."""
    corpo = c.venda_interna()
    corpo["itens"][0].update(vUnComLiq_dec="45.1234567890", vProdLiq_cents=9025)
    corpo["itens"][1].update(vUnComLiq_dec="27", vProdLiq_cents=2700)
    corpo["total"]["vProdLiqTot_cents"] = 11725
    return corpo


async def test_onb_103_valor_liquido_vai_da_rota_ao_xml(cliente, tenant_pronto):
    inf = await _xml(cliente, tenant_pronto, com_liquido(), "nfe")
    assert _t(inf, "det/prod/vUnComLiq") == "45.1234567890"
    assert [e.text for e in inf.iter(f"{NS}vProdLiq")] == ["90.25", "27.00"]
    assert _tags(inf, "total") == ["vProdLiqTot", "ICMSTot"]
    assert _t(inf, "total/vProdLiqTot") == "117.25"


async def test_onb_103_valor_liquido_na_nfce_pela_rota(cliente, tenant_pronto):
    corpo = c.nfce_pagamentos()
    corpo["itens"][0].update(vUnComLiq_dec="83.00", vProdLiq_cents=8300)
    corpo["total"]["vProdLiqTot_cents"] = 8300
    inf = await _xml(cliente, tenant_pronto, corpo, "nfce")
    assert _t(inf, "det/prod/vProdLiq") == _t(inf, "total/vProdLiqTot") == "83.00"


@pytest.mark.parametrize("cents", [9024, 9026])
def test_onb_103_tolerancia_de_um_centavo_do_valor_liquido(cents):
    corpo = com_liquido()
    corpo["itens"][0]["vProdLiq_cents"] = cents
    corpo["total"]["vProdLiqTot_cents"] = cents + 2700
    # 2 x 45,1234567890 = 90,246913578: 90,24 e 90,25 cabem na tolerância; 90,26 não.
    esperado = [] if cents == 9024 else [(1, "vProdLiq")]
    assert [(d["item"], d["tag"]) for d in _erros(corpo)] == esperado


@pytest.mark.parametrize("cents", [2698, 2699, 2701, 2702])
def test_onb_103_diferenca_de_um_centavo_exato_passa(cents):
    """1 x 27,00: a 1279 só recusa diferença maior que 0,01."""
    corpo = com_liquido()
    corpo["itens"][1]["vProdLiq_cents"] = cents
    corpo["total"]["vProdLiqTot_cents"] = 9025 + cents
    esperado = [(2, "vProdLiq")] if cents in {2698, 2702} else []
    assert [(d["item"], d["tag"]) for d in _erros(corpo)] == esperado


@pytest.mark.parametrize(
    ("mudar", "codigo", "tag"),
    [
        (
            lambda d: (
                d["itens"][0].update(vProdLiq_cents=9000),
                d["total"].update(vProdLiqTot_cents=11700),
            ),
            "REGRA_LEIAUTE",
            "vProdLiq",
        ),
        (lambda d: d["total"].pop("vProdLiqTot_cents"), "TOTAL_DIVERGENTE", "vProdLiqTot"),
        (lambda d: d["total"].update(vProdLiqTot_cents=11726), "TOTAL_DIVERGENTE", "vProdLiqTot"),
        (lambda d: d["itens"][0].pop("vUnComLiq_dec"), "REGRA_LEIAUTE", "prod/vUnComLiq"),
        (lambda d: d["itens"][0].pop("vProdLiq_cents"), "REGRA_LEIAUTE", "prod/vProdLiq"),
    ],
    ids=["1279", "1282", "1283", "sem-vUnComLiq", "sem-vProdLiq"],
)
async def test_onb_103_valor_liquido_recusado_pela_rota(cliente, tenant_pronto, mudar, codigo, tag):
    corpo = com_liquido()
    mudar(corpo)
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    assert erro["codigo"] == codigo
    assert [d["tag"] for d in erro["detalhes"]] == [tag]


def test_onb_103_valor_liquido_e_opcional_e_a_1279_so_vale_na_nota_normal():
    """1278 (I11c-10) é "Implementação futura": a falta do valor líquido não recusa; 1279 só olha finNFe 1."""
    assert _erros(c.venda_interna()) == []
    corpo = com_liquido()
    corpo["itens"][1].pop("vUnComLiq_dec"), corpo["itens"][1].pop("vProdLiq_cents")
    corpo["total"]["vProdLiqTot_cents"] = 9025
    assert _erros(corpo) == []
    corpo = c.complementar()
    corpo["itens"][0].update(vUnComLiq_dec="1", vProdLiq_cents=900)
    corpo["total"]["vProdLiqTot_cents"] = 900
    assert _erros(corpo) == []


# ------------------------------------------------------------------ ONB-103: Simples Nacional (NT 2026.005)


def com_simples(crt: str, regime: str | None, *, g: bool, sn: tuple[str, ...]) -> dict:
    """Venda com IBS/CBS do emitente `crt`/`regime`: `g` = leva `gIBSCBS`; `sn` = grupos do `gTribSN`."""
    corpo = c.com_ibs_cbs()
    corpo["emitente"]["crt"] = crt
    if regime is not None:
        corpo["emitente"]["tpRegimeIBSCBS"] = regime
    item = corpo["itens"][0]
    if crt != "3" or regime is not None:
        item["cAtivSN"] = "01"
    if crt in {"1", "4"}:
        item["ICMS"] = {"orig": "0", "CSOSN": "102"}
        corpo["total"].update(vBC_cents=0, vICMS_cents=0)
    total = corpo["total"]["IBSCBSTot"]
    if not g:
        item["IBSCBS"].pop("gIBSCBS")
        corpo["total"]["IBSCBSTot"] = total = {"vBCIBSCBS_cents": 0}
    elif crt == "2" and regime is None:
        item["IBSCBS"]["gIBSCBS"]["gCBS"] = {"pCBS_ppm": 0, "vCBS_cents": 0}
        total["gCBS"]["vCBS_cents"] = 0
    if sn:
        item["IBSCBS"]["gTribSN"] = {nome: copy.deepcopy(SN[nome]) for nome in sn}
        total["gTribSN"] = {**TOTAL_SN, **({} if "gIBSSN" in sn else {"vIBSSN_cents": 0})}
    return corpo


AMBOS = ("gIBSSN", "gCBSSN")
SO_CBS = ("gCBSSN",)
#: NT 2026.005 v1.01, §2.3, p. 6: (CRT, tpRegimeIBSCBS, gIBSCBS, gTribSN).
TABELA = [
    ("1", "1", True, ()),
    ("2", "1", True, ()),
    ("1", None, False, AMBOS),
    ("2", None, True, SO_CBS),
    ("3", "2", True, AMBOS),
    ("3", "3", True, SO_CBS),
    ("3", "4", True, ()),
]


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
@pytest.mark.parametrize(("crt", "regime", "g", "sn"), TABELA)
async def test_onb_103_tabela_do_regime_vai_da_rota_ao_xml(
    cliente, tenant_pronto, modelo, crt, regime, g, sn
):
    corpo = com_simples(crt, regime, g=g, sn=sn)
    if modelo == "nfce":
        corpo["nfce"] = {"url_qrcode": c.URL_QRCODE, "url_consulta": c.URL_CONSULTA}
    inf = await _xml(cliente, tenant_pronto, corpo, modelo)
    assert _t(inf, "emit/CRT") == crt
    assert _t(inf, "emit/tpRegimeIBSCBS") == regime
    assert _t(inf, "det/prod/cAtivSN") == "01"
    ibscbs = _tags(inf, "det/imposto/IBSCBS")
    assert ("gIBSCBS" in ibscbs) is g
    assert _tags(inf, "det/imposto/IBSCBS/gTribSN") == list(sn)
    if sn:
        assert _t(inf, "det/imposto/IBSCBS/gTribSN/gCBSSN/vCBSSN") == "0.90"
        assert _t(inf, "total/IBSCBSTot/gTribSN/vCBSSN") == "0.90"
        assert _t(inf, "total/IBSCBSTot/gTribSN/vIBSSN") == ("0.10" if sn == AMBOS else "0.00")
    else:
        assert _tags(inf, "total/IBSCBSTot/gTribSN") == []


@pytest.mark.parametrize(
    ("crt", "regime"),
    [("1", "2"), ("1", "3"), ("1", "4"), ("2", "2"), ("3", "1"), ("4", "1"), ("4", "4")],
)
async def test_onb_103_regime_fora_do_crt_recusado_pela_rota(cliente, tenant_pronto, crt, regime):
    corpo = c.simples_credito()
    if crt in {"2", "3"}:
        corpo = c.venda_interna()
    elif crt == "4":
        corpo["itens"][0]["ICMS"] = {"orig": "0", "CSOSN": "102"}
    _emitente(corpo, crt=crt, tpRegimeIBSCBS=regime)
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    assert [(d["tag"], d["recebido"]) for d in erro["detalhes"]] == [
        ("emit/tpRegimeIBSCBS", regime)
    ]
    assert "NT 2026.005 v1.01, §2.1" in erro["detalhes"][0]["regra"]
    aceitos = {"1": ["1"], "2": ["1"], "3": ["2", "3", "4"], "4": "ausente"}
    assert erro["detalhes"][0]["esperado"] == aceitos[crt]


@pytest.mark.parametrize(
    ("crt", "regime", "g", "sn", "tag"),
    [
        ("1", None, True, AMBOS, "IBSCBS/gIBSCBS"),
        ("1", None, False, SO_CBS, "IBSCBS/gTribSN/gIBSSN"),
        ("1", "1", True, AMBOS, "IBSCBS/gTribSN"),
        ("2", "1", True, SO_CBS, "IBSCBS/gTribSN"),
        ("3", "4", True, SO_CBS, "IBSCBS/gTribSN"),
        ("2", None, True, AMBOS, "IBSCBS/gTribSN/gIBSSN"),
        ("3", "3", True, AMBOS, "IBSCBS/gTribSN/gIBSSN"),
        ("3", "2", True, SO_CBS, "IBSCBS/gTribSN/gIBSSN"),
        ("4", None, False, (), "IBSCBS"),
    ],
)
async def test_onb_103_grupo_contrario_a_tabela_recusado_pela_rota(
    cliente, tenant_pronto, crt, regime, g, sn, tag
):
    corpo = com_simples(crt, regime, g=g, sn=sn)
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    assert erro["codigo"] == "REGRA_LEIAUTE"
    assert [d["tag"] for d in erro["detalhes"]] == [tag]
    [detalhe] = erro["detalhes"]
    assert f"NT 2026.005 v1.01, §2.3 (p. {7 if crt == '4' else 6})" in detalhe["regra"]
    assert f"(CRT {crt}, tpRegimeIBSCBS {regime or 'ausente'})" in detalhe["regra"]
    falta = tag.endswith("gIBSSN") and sn == SO_CBS
    esperado = ("informado", None) if falta else ("ausente", "informado")
    assert (detalhe["esperado"], detalhe["recebido"]) == esperado


@pytest.mark.parametrize(("ano", "aceita"), [(2026, True), (2027, False)])
def test_onb_103_cbs_do_excesso_de_sublimite_sai_zerada_desde_2027(ano, aceita):
    corpo = com_simples("2", None, g=True, sn=SO_CBS)
    c.ibs_cbs_no_ano(corpo, ano)
    corpo["dhEmi"] = "2026-12-10T10:00:00-03:00" if ano == 2026 else "2027-01-01T00:00:00-03:00"
    assert _erros(corpo) == []
    corpo["itens"][0]["IBSCBS"]["gIBSCBS"]["gCBS"] = {"pCBS_ppm": 9000, "vCBS_cents": 90}
    corpo["total"]["IBSCBSTot"]["gCBS"]["vCBS_cents"] = 90
    recusa = [("IBSCBS/gIBSCBS/gCBS/pCBS", 0, 9000)]
    achado = [(d["tag"], d["esperado"], d["recebido"]) for d in _erros(corpo)]
    assert achado == ([] if aceita else recusa)


@pytest.mark.parametrize(
    ("crt", "regime", "g"),
    [("1", None, False), ("2", None, True), ("3", "2", True), ("3", "3", True)],
)
def test_onb_103_falta_de_gtribsn_e_de_cativsn_nao_recusa(crt, regime, g):
    """Os campos são 0-1 no XSD e a NT não dá regra (nem rejeição) que os exija: o autorizador aceita sem eles."""
    corpo = com_simples(crt, regime, g=g, sn=())
    corpo["itens"][0].pop("cAtivSN")
    assert _erros(corpo) == []


@pytest.mark.parametrize(("crt", "regime"), [("2", None), ("1", "1"), ("2", "1"), ("3", "2")])
def test_onb_103_gibscbs_exigido_pelo_cst_fora_do_optante_puro(crt, regime):
    """UB13-30 (1022): a exceção 2 é só do CRT 1 sem `tpRegimeIBSCBS`."""
    erros = _erros(com_simples(crt, regime, g=False, sn=()))
    assert [d["regra"] for d in erros] == ["NT 2025.002-RTC v1.61, UB13-30 (rejeição 1022)"]


@pytest.mark.parametrize(("crt", "regime"), [("1", "1"), ("2", "1")])
def test_onb_103_aliquota_da_cbs_conferida_no_simples_com_regime_regular(crt, regime):
    """UB56-10, exceção 4: só o CRT 2 sem `tpRegimeIBSCBS` escapa da alíquota da CBS do ano."""
    corpo = com_simples(crt, regime, g=True, sn=())
    corpo["ambiente"] = "producao"
    corpo["itens"][0]["IBSCBS"]["gIBSCBS"]["gCBS"] = {"pCBS_ppm": 8000, "vCBS_cents": 80}
    corpo["total"]["IBSCBSTot"]["gCBS"]["vCBS_cents"] = 80
    assert [d["regra"] for d in _erros(corpo)] == [
        "NT 2025.002-RTC v1.61, UB56-10/UB56-20 (rejeição 1037)"
    ]
    corpo["ambiente"] = "homologacao"
    assert _erros(corpo) == []


@pytest.mark.parametrize("ambiente", ["producao", "homologacao"])
def test_onb_103_cbs_zerada_do_excesso_de_sublimite_dispensa_a_aliquota_do_ano(ambiente):
    corpo = com_simples("2", None, g=True, sn=SO_CBS)
    corpo["ambiente"] = ambiente
    assert _erros(corpo) == []


def test_onb_103_devolucao_espelha_a_nota_do_fornecedor():
    """§2.4: na devolução o IBSCBS é o da nota devolvida, então a tabela do CRT de quem emite não se aplica."""
    corpo = com_simples("1", None, g=True, sn=AMBOS)
    devolucao = c.devolucao()
    corpo.update({k: devolucao[k] for k in ("destinatario", "finNFe", "indFinal", "NFref", "pag")})
    corpo["itens"][0]["CFOP"] = "5202"
    assert _erros(corpo) == []


def test_onb_103_monofasico_nao_leva_gtribsn():
    """§2.3, p. 7: com CST 620 o gIBSCBSMono é preenchido e o gTribSN não."""
    corpo = c.monofasico()
    _emitente(corpo, crt="3", tpRegimeIBSCBS="2")
    assert _erros(corpo) == []
    corpo["itens"][0]["IBSCBS"]["gTribSN"] = copy.deepcopy(SN)
    corpo["total"]["IBSCBSTot"]["gTribSN"] = dict(TOTAL_SN)
    [detalhe] = _erros(corpo)
    assert detalhe["tag"] == "IBSCBS/gTribSN" and "§2.3 (p. 7)" in detalhe["regra"]


@pytest.mark.parametrize(
    ("crt", "regime", "aceito"),
    [("3", None, False), ("3", "4", True), ("4", None, True), ("1", None, True)],
)
async def test_onb_103_cativsn_so_de_optante_ou_com_opcao_pendente(
    cliente, tenant_pronto, crt, regime, aceito
):
    corpo = c.venda_interna() if crt == "3" else c.simples_credito()
    if crt == "4":
        corpo["itens"][0]["ICMS"] = {"orig": "0", "CSOSN": "102"}
    _emitente(corpo, crt=crt, **({"tpRegimeIBSCBS": regime} if regime else {}))
    corpo["itens"][0]["cAtivSN"] = "90"
    if aceito:
        inf = await _xml(cliente, tenant_pronto, corpo, "nfe")
        assert _t(inf, "det/prod/cAtivSN") == "90"
        return
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    assert [(d["item"], d["tag"]) for d in erro["detalhes"]] == [(1, "cAtivSN")]


@pytest.mark.parametrize(
    ("mudar", "tag"),
    [
        (lambda t: t.pop("gTribSN"), "IBSCBSTot/gTribSN/vCBSSN"),
        (lambda t: t["gTribSN"].update(vIBSSN_cents=11), "IBSCBSTot/gTribSN/vIBSSN"),
        (lambda t: t["gTribSN"].update(vCBSSN_cents=89), "IBSCBSTot/gTribSN/vCBSSN"),
    ],
    ids=["1275", "1277", "1284"],
)
async def test_onb_103_total_do_simples_recusado_pela_rota(cliente, tenant_pronto, mudar, tag):
    corpo = com_simples("1", None, g=False, sn=AMBOS)
    mudar(corpo["total"]["IBSCBSTot"])
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    assert erro["codigo"] == "TOTAL_DIVERGENTE"
    assert tag in [d["tag"] for d in erro["detalhes"]]


async def test_onb_103_total_do_simples_sem_item_recusado_1276(cliente, tenant_pronto):
    corpo = com_simples("1", None, g=False, sn=())
    corpo["total"]["IBSCBSTot"]["gTribSN"] = dict(TOTAL_SN)
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    assert erro["codigo"] == "TOTAL_DIVERGENTE"


# ------------------------------------------------------------------ idempotência de pedido já gravado


async def test_onb_102_103_repeticao_de_pedido_gravado_antes_dos_campos_novos(
    cliente, tenant_pronto, sessao_db
):
    """O hash gravado antes deste lote não tem os campos novos: a repetição devolve o mesmo documento (200)."""
    corpo = c.venda_interna()
    corpo["referencia"] = uuid.uuid4().hex
    assert (await _emitir(cliente, tenant_pronto, corpo, "nfe")).status_code == 201
    dados = PedidoV2In.model_validate(corpo).model_dump(mode="json")
    antigo = {k: v for k, v in dados.items() if k not in {"gPgtoVinc", "tpEmis", "dhCont", "xJust"}}
    antigo["emitente"].pop("tpRegimeIBSCBS")
    antigo["total"].pop("vProdLiqTot_cents")
    for item in antigo["itens"]:
        item.pop("vUnComLiq_dec"), item.pop("cAtivSN")
    registro = await sessao_db.scalar(
        select(DocumentoV2).where(DocumentoV2.referencia == corpo["referencia"])
    )
    assert registro.hash_pedido == hash_canonico(antigo)
    repetida = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert repetida.status_code == 200, repetida.text
    corpo["cobr"] = com_cobranca()["cobr"]
    assert (await _emitir(cliente, tenant_pronto, corpo, "nfe")).status_code == 409


# ------------------------------------------------------------------ capacidades


async def test_onb_102_103_capacidades_declaram_os_grupos_novos(cliente, tenant_pronto):
    corpo = (await cliente.get("/v2/capacidades", headers=tenant_pronto["cabecalho"])).json()
    conteudo = next(m for m in corpo["modelos"] if m["modelo"] == "nfe")["conteudo_fiscal"]
    texto = " ".join(conteudo["grupos"])
    assert all(
        g in texto for g in ("cobr", "gPgtoVinc", "vProdLiqTot", "tpRegimeIBSCBS", "cAtivSN")
    )
    assert {"cobr", "vProdLiq_cents"}.isdisjoint(i["capacidade"] for i in conteudo["indisponiveis"])


# ------------------------------------------------------------------ v1


async def test_onb_103_regime_do_emitente_na_v1(cliente, tenant_pronto):
    """`/v1/nfe/gerar` monta o emitente fora do conteúdo pronto: a mesma tag e a mesma recusa."""
    corpo = copy.deepcopy(PEDIDO)
    corpo["emitente"] |= {"crt": "3", "tpRegimeIBSCBS": "4"}
    resposta = await cliente.post("/v1/nfe/gerar", json=corpo, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 201, resposta.text
    xml = resposta.json()["xml"].encode()
    validar_xsd(xml)
    emit = etree.fromstring(xml).find(f"{NS}infNFe/{NS}emit")
    assert [etree.QName(f).localname for f in emit][-2:] == ["CRT", "tpRegimeIBSCBS"]

    corpo["emitente"]["tpRegimeIBSCBS"] = "1"
    resposta = await cliente.post("/v1/nfe/gerar", json=corpo, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 422, resposta.text
    [detalhe] = resposta.json()["detalhes"]
    assert (detalhe["tag"], detalhe["recebido"]) == ("emit/tpRegimeIBSCBS", "1")


# ------------------------------------------------------------------ tabela CRT x regime x grupos


@pytest.mark.parametrize("gibscbs", [False, True])
@pytest.mark.parametrize(
    ("gtribsn", "ibs_sn", "cbs_sn"),
    [(False, False, False), (True, False, True), (True, True, False), (True, True, True)],
)
def test_onb_103_tabela_crt_regime_e_grupos(gibscbs, gtribsn, ibs_sn, cbs_sn):
    """NT 2026.005 v1.01, §2.3 (p. 6): o que cada linha exige ou veda, escrito à mão a partir da tabela."""
    completo = ibs_sn and cbs_sn
    so_cbs = {
        "SEM_CBS_DO_SIMPLES": not cbs_sn,
        "IBS_DO_SIMPLES_INDEVIDO": ibs_sn,
    }
    esperado = {
        ("1", None): {"GIBSCBS_INDEVIDO": gibscbs, "SIMPLES_INCOMPLETO": not completo},
        ("1", "1"): {"SIMPLES_INDEVIDO": gtribsn},
        ("2", "1"): {"SIMPLES_INDEVIDO": gtribsn},
        ("2", None): so_cbs,
        ("3", None): {},
        ("3", "2"): {"PENDENTE_INCOMPLETO": not (gibscbs and completo)},
        ("3", "3"): so_cbs,
        ("3", "4"): {"SIMPLES_INDEVIDO": gtribsn},
        ("4", None): {"MEI_COM_GRUPOS": gibscbs or gtribsn},
    }
    for (crt, regime), quebras in esperado.items():
        achadas = quebras_dos_grupos(
            crt, regime, gibscbs=gibscbs, gtribsn=gtribsn, ibs_sn=ibs_sn, cbs_sn=cbs_sn
        )
        assert [q.name for q in achadas] == [nome for nome, ha in quebras.items() if ha], (
            crt,
            regime,
        )


def test_onb_103_regime_aceito_em_cada_crt():
    """NT 2026.005 v1.01, §2.1 (p. 5)."""
    aceitos = {crt: "".join(r for r in "1234" if regime_cabe(crt, r)) for crt in "1234"}
    assert aceitos == {"1": "1", "2": "1", "3": "234", "4": ""}
    assert all(regime_cabe(crt, None) for crt in "1234")
    assert [optante_ou_pendente(crt, None) for crt in "1234"] == [True, True, False, True]
    assert optante_ou_pendente("3", "2")
