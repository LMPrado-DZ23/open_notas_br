"""NF-e (55) e NFC-e (65) emitidas em 2027: os casos ONB-R27-01 a 07, 11, 13, 14 e 16, um teste por caso (id no nome).

Valores em centavos, calculados à mão no pedido, nunca pelo motor. ICMS de 18 % é sintético; CBS 10,4 % (Resolução do
Senado 61/2026 com o art. 347 da LC 214/2025); IBS 0,05 % da UF e 0,05 % do município (LC 214/2025, art. 344).
Fontes das regras: `app.nfe.vigencias` e `app.rtc.simples_nfe`.
"""

from __future__ import annotations

import copy
import hashlib
import re
import uuid
from datetime import date
from pathlib import Path

import pytest
import yaml
from app.certificates.cofre import CertificadoA1
from app.contrato_v2.avisos import avisos_do_pedido
from app.contrato_v2.pedido import PedidoV2In, converter
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.nfe import vigencias
from app.nfe.assinatura import assinar_nfe
from app.nfe.validacao import validar_xsd
from app.rtc import simples_nfe
from app.tributario.reforma import cbs_fixada_por_ato
from lxml import etree
from pydantic import ValidationError

from tests import nfe_conteudo_comum as c
from tests.contrato_v2_comum import cabecalho
from tests.nfe_comum import tenant_com_escopo
from tests.test_fase2_certificado import SENHA, gerar_pfx

RAIZ = Path(__file__).resolve().parent.parent
NS = "{http://www.portalfiscal.inf.br/nfe}"
L = CodigoErro.REGRA_LEIAUTE
T = CodigoErro.TOTAL_DIVERGENTE
I = CodigoErro.TRIBUTO_INCONSISTENTE  # noqa: E741
JANEIRO = "2027-01-04T10:00:00-03:00"
ABRIL_26 = "2027-04-26T10:00:00-03:00"
ABRIL_27 = "2027-04-27T10:00:00-03:00"
VIRADA_VESPERA = "2026-12-31T23:59:00-03:00"

#: vProd, vICMS, vBC do IBS/CBS, vCBS, vIBSUF, vIBSMun, vItem (= vNFTot).
E1 = (100000, 18000, 82000, 8528, 41, 41, 108610)
E2 = (92072, 16573, 75499, 7852, 38, 38, 100000)
E3 = (92074, 14667, 66818, 6949, 33, 33, 88500)
E4 = (4603, 829, 3774, 393, 2, 2, 5000)
E3_EXTRA = {"vDesc_cents": 13351, "vFrete_cents": 2762}


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


# ------------------------------------------------------------------ montagem dos pedidos


def _g(base: int, cbs: int, uf: int, mun: int, *, p_cbs: int = 104000) -> dict:
    return {
        "vBC_cents": base,
        "gIBSUF": {"pIBSUF_ppm": 500, "vIBSUF_cents": uf},
        "gIBSMun": {"pIBSMun_ppm": 500, "vIBSMun_cents": mun},
        "vIBS_cents": uf + mun,
        "gCBS": {"pCBS_ppm": p_cbs, "vCBS_cents": cbs},
    }


def _item(numeros: tuple[int, ...], n: int = 1, **extra) -> dict:
    v_prod, icms, base, cbs, uf, mun, v_item = numeros
    bc_icms = v_prod - extra.get("vDesc_cents", 0) + extra.get("vFrete_cents", 0)
    return c._item(
        f"P{n}",
        "5102",
        "1.0000",
        v_prod,
        v_prod,
        **{
            "ICMS": {
                "orig": "0",
                "CST": "00",
                "modBC": "3",
                "vBC_cents": bc_icms,
                "pICMS_ppm": 180000,
                "vICMS_cents": icms,
            },
            "IBSCBS": {"CST": "000", "cClassTrib": "000001", "gIBSCBS": _g(base, cbs, uf, mun)},
            "vItem_cents": v_item,
            **extra,
        },
    )


def _ibscbs_tot(base: int, cbs: int, uf: int, mun: int) -> dict:
    zeros = {"vDif_cents": 0, "vDevTrib_cents": 0}
    credito = {"vCredPres_cents": 0, "vCredPresCondSus_cents": 0}
    return {
        "vBCIBSCBS_cents": base,
        "gIBS": {
            "gIBSUF": {**zeros, "vIBSUF_cents": uf},
            "gIBSMun": {**zeros, "vIBSMun_cents": mun},
            "vIBS_cents": uf + mun,
            **credito,
        },
        "gCBS": {**zeros, "vCBS_cents": cbs, **credito},
    }


def _pedido(itens: list[dict], dh: str = JANEIRO, *, modelo: str = "55", **extra) -> dict:
    """Regime normal: totais somados aqui; pagamento em dinheiro do valor da nota com os tributos."""

    def soma(campo: str) -> int:
        return sum(i.get(campo, 0) for i in itens)

    g = [i["IBSCBS"]["gIBSCBS"] for i in itens]
    total = {
        "vBC_cents": sum(i["ICMS"]["vBC_cents"] for i in itens),
        "vICMS_cents": sum(i["ICMS"]["vICMS_cents"] for i in itens),
        "vProd_cents": soma("vProd_cents"),
        "vDesc_cents": soma("vDesc_cents"),
        "vFrete_cents": soma("vFrete_cents"),
        "vNF_cents": soma("vProd_cents") - soma("vDesc_cents") + soma("vFrete_cents"),
        "IBSCBSTot": _ibscbs_tot(
            sum(x["vBC_cents"] for x in g),
            sum(x["gCBS"]["vCBS_cents"] for x in g),
            sum(x["gIBSUF"]["vIBSUF_cents"] for x in g),
            sum(x["gIBSMun"]["vIBSMun_cents"] for x in g),
        ),
        "vNFTot_cents": soma("vItem_cents"),
        "vPIS_cents": 0,
        "vCOFINS_cents": 0,
    }
    corpo = c._base(
        itens,
        total,
        dhEmi=dh,
        pag={"detPag": [{"tPag": "01", "vPag_cents": soma("vItem_cents")}]},
        **extra,
    )
    return _nfce(corpo) if modelo == "65" else corpo


def _nfce(corpo: dict) -> dict:
    corpo.pop("destinatario", None)
    corpo["nfce"] = {"url_qrcode": c.URL_QRCODE, "url_consulta": c.URL_CONSULTA}
    return corpo


def _com_pis_cofins(corpo: dict) -> dict:
    """PIS e COFINS que a nota de 2026 e a NFC-e ainda levam (CST 07, sem valor)."""
    for item in corpo["itens"]:
        item.update(copy.deepcopy(c.NT))
    return corpo


def _sem_v_item(corpo: dict) -> dict:
    """Sem `vItem` e `vNFTot`: o pagamento volta a fechar com o `vNF`."""
    for item in corpo["itens"]:
        item.pop("vItem_cents", None)
    corpo["total"].pop("vNFTot_cents", None)
    corpo["pag"]["detPag"] = [{"tPag": "01", "vPag_cents": corpo["total"]["vNF_cents"]}]
    return corpo


PIS_COFINS_49 = {
    "PIS": {"CST": "49", "vBC_cents": 0, "pPIS_ppm": 0, "vPIS_cents": 0},
    "COFINS": {"CST": "49", "vBC_cents": 0, "pCOFINS_ppm": 0, "vCOFINS_cents": 0},
}
SO_CST = {"CST": "000", "cClassTrib": "000001"}
TRIB_SN = {
    "gIBSSN": {"pIBSSN_ppm": 100, "vIBSSN_cents": 10},  # 1.000,00 x 0,01 % = 0,10
    "gCBSSN": {"pCBSSN_ppm": 9000, "vCBSSN_cents": 900},  # 1.000,00 x 0,9 % = 9,00
}


def _simples(
    ibscbs: dict | None = SO_CST,
    dh: str = JANEIRO,
    *,
    crt: str = "1",
    modelo: str = "55",
    completo: bool = False,
    **item,
) -> dict:
    """Um item de 1.000,00 de optante do Simples; `completo` põe `vItem` e `vNFTot`."""
    det = c._item(
        "S1",
        "5102",
        "1.0000",
        100000,
        100000,
        ICMS={"orig": "0", "CSOSN": "102"},
        **copy.deepcopy(PIS_COFINS_49),
        **item,
    )
    zerados = ("vBC", "vICMS", "vDesc", "vPIS", "vCOFINS")
    total = {"vProd_cents": 100000, "vNF_cents": 100000, **{f"{t}_cents": 0 for t in zerados}}
    if ibscbs is not None:
        det["IBSCBS"] = copy.deepcopy(ibscbs)
        total["IBSCBSTot"] = {"vBCIBSCBS_cents": 0}
        if "gTribSN" in ibscbs:
            total["IBSCBSTot"]["gTribSN"] = {"vIBSSN_cents": 10, "vCBSSN_cents": 900}
    if completo:
        det["vItem_cents"] = total["vNFTot_cents"] = 100000
    corpo = c._base([det], total, dhEmi=dh, pag={"detPag": [{"tPag": "01", "vPag_cents": 100000}]})
    corpo["emitente"]["crt"] = crt
    if crt == "2":  # CRT 2 informa CST do ICMS (N12a-10)
        det["ICMS"] = {"orig": "0", "CST": "41"}
    return _nfce(corpo) if modelo == "65" else corpo


def _por_fora(crt: str = "1", regime: str | None = "1", *, p_cbs: int = 104000, **extra) -> dict:
    """Optante com o `gIBSCBS` cheio sobre 1.000,00: IBS 0,50 + 0,50 e a CBS da alíquota."""
    cbs = p_cbs // 10
    corpo = _simples({**SO_CST, "gIBSCBS": _g(100000, cbs, 50, 50, p_cbs=p_cbs)}, crt=crt, **extra)
    corpo["total"]["IBSCBSTot"] = _ibscbs_tot(100000, cbs, 50, 50)
    if regime is not None:
        corpo["emitente"]["tpRegimeIBSCBS"] = regime
    return corpo


# ------------------------------------------------------------------ conferência


def _aceito(corpo: dict, modelo: str = "55"):
    return converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo)


def _recusa(corpo: dict, codigo: CodigoErro, modelo: str = "55") -> list[dict]:
    with pytest.raises(ErroDeCliente) as exc:
        _aceito(corpo, modelo)
    assert exc.value.codigo is codigo, exc.value.extras
    return exc.value.extras["detalhes"]


def _codigos(detalhes: list[dict]) -> str:
    return " | ".join(str(d.get("regra")) for d in detalhes)


def _xml_no_xsd(corpo: dict, certificado: CertificadoA1, modelo: str = "55") -> etree._Element:
    xml = c.gerar(corpo, modelo)
    assert validar_xsd(assinar_nfe(xml, certificado)) is None
    return etree.fromstring(xml)


def _texto(raiz: etree._Element, caminho: str) -> str | None:
    return raiz.findtext(".//" + "/".join(NS + t for t in caminho.split("/")))


# ------------------------------------------------------------------ 01: vItem


@pytest.mark.parametrize(
    ("numeros", "extra"),
    [
        pytest.param(E1, {}, id="ONB-R27-01-a-16-a"),
        pytest.param(E2, {}, id="ONB-R27-01-c-14-a"),
        pytest.param(E3, E3_EXTRA, id="ONB-R27-01-d"),
        pytest.param(E4, {}, id="ONB-R27-07-a"),
    ],
)
def test_nota_completa_de_2027_aceita_e_valida_no_xsd(numeros, extra, certificado) -> None:
    raiz = _xml_no_xsd(_pedido([_item(numeros, **extra)]), certificado)
    esperado = f"{numeros[-1] // 100}.{numeros[-1] % 100:02d}"
    assert _texto(raiz, "det/vItem") == _texto(raiz, "total/vNFTot") == esperado


def test_ONB_R27_01_b_vitem_sem_os_tributos_e_recusado() -> None:
    corpo = _pedido([_item((*E1[:-1], 100000))])
    corpo["total"]["vNFTot_cents"] = 108610
    detalhes = _recusa(corpo, T)
    assert [
        {k: d[k] for k in ("item", "tag", "esperado", "recebido", "diferenca_cents")}
        for d in detalhes
        if d.get("item")
    ] == [
        {
            "item": 1,
            "tag": "vItem",
            "esperado": 108610,
            "recebido": 100000,
            "diferenca_cents": -8610,
        }
    ]


def _de_2026(v_item: int, dh: str) -> dict:
    """1.000,00 com CBS de 0,9 % e IBS de 0,1 % sobre 820,00: 7,38 e 0,82, fora do `vItem`."""
    item = _item((100000, 18000, 82000, 738, 82, 0, v_item))
    g = item["IBSCBS"]["gIBSCBS"]
    g["gCBS"]["pCBS_ppm"], g["gIBSUF"]["pIBSUF_ppm"], g["gIBSMun"]["pIBSMun_ppm"] = 9000, 1000, 0
    corpo = _com_pis_cofins(_pedido([item], dh))
    corpo["pag"]["detPag"][0]["vPag_cents"] = 100000
    return corpo


@pytest.mark.parametrize(
    "dh",
    [
        pytest.param(VIRADA_VESPERA, id="ONB-R27-01-e-14-d"),
        pytest.param("2027-01-01T02:30:00Z", id="ONB-R27-01-f"),
    ],
)
def test_ate_31_12_2026_em_brasilia_vale_a_regra_de_2026(dh) -> None:
    _aceito(_de_2026(100000, dh))
    vitem = [d for d in _recusa(_de_2026(100820, dh), T) if d["tag"] == "vItem"]
    assert vitem[0]["esperado"] == 100000


def test_primeiro_minuto_de_2027_em_brasilia_ja_e_a_regra_nova() -> None:
    _aceito(_pedido([_item(E1)], "2027-01-01T00:00:00-03:00"))
    # As alíquotas de 2026 seguem aceitas até 28/02 (NT 2025.002-RTC v1.62, p. 7), e o `vItem` já soma os tributos.
    _aceito(_de_2026(100820, "2027-01-01T03:00:00Z"))
    vitem = [d for d in _recusa(_de_2026(100000, "2027-01-01T03:00:00Z"), T) if d["tag"] == "vItem"]
    assert vitem[0]["esperado"] == 100820


@pytest.mark.parametrize(
    ("dh", "recusadas"),
    [
        pytest.param("2027-02-28T23:59:59-03:00", [], id="ultimo-segundo-do-teste"),
        pytest.param("2027-03-01T02:59:59Z", [], id="ainda-fevereiro-em-brasilia"),
        pytest.param("2027-03-01T00:00:00-03:00", ["1026", "1036", "1037"], id="marco"),
    ],
)
def test_aliquotas_de_2026_valem_ate_o_fim_de_fevereiro_em_brasilia(dh, recusadas) -> None:
    corpo = _de_2026(100820, dh)
    if recusadas:
        assert re.findall(r"rejeição (\d+)", _codigos(_recusa(corpo, L))) == recusadas
    else:
        _aceito(corpo)


@pytest.mark.parametrize("v_item", [100000, 132000, 123456])
def test_ONB_R27_01_g_importacao_fica_sem_conferencia_do_vitem(v_item) -> None:
    """VB01-10, exceção 2. Em 2026 o motor continua conferindo, como antes (1.000 + II 200 + IPI 120 = 1.320)."""
    corpo = c.importacao()
    corpo["itens"][0]["IBSCBS"] = {"CST": "000", "cClassTrib": "000001"}
    corpo["itens"][0]["IBSCBS"]["gIBSCBS"] = _g(100000, 10400, 50, 50)
    corpo["total"]["IBSCBSTot"] = _ibscbs_tot(100000, 10400, 50, 50)
    corpo["itens"][0]["vItem_cents"] = corpo["total"]["vNFTot_cents"] = v_item
    corpo["dhEmi"] = JANEIRO
    _aceito(corpo)

    de_2026 = {**c.importacao(), "dhEmi": VIRADA_VESPERA}
    de_2026["itens"][0]["vItem_cents"] = de_2026["total"]["vNFTot_cents"] = v_item
    if v_item == 132000:
        _aceito(de_2026)
    else:
        assert "vItem" in [d["tag"] for d in _recusa(de_2026, T)]


def test_ONB_R27_01_h_vitem_inclui_o_imposto_seletivo() -> None:
    seletivo = {"CSTIS": "000", "cClassTribIS": "000001", "vBCIS_cents": 100000}
    seletivo |= {"pIS_ppm": 5000, "vIS_cents": 500}
    # base 82000 + 500 = 82500: CBS 8580, IBS 41,25 -> 41 e 41; vItem = 100000 + 8580 + 82 + 500
    item = _item((100000, 18000, 82500, 8580, 41, 41, 109162), IS=seletivo)
    corpo = _pedido([item])
    corpo["total"]["ISTot"] = {"vIS_cents": 500}
    detalhes = _recusa_ou_nada(corpo)
    assert not [d for d in detalhes if d.get("tag") == "vItem"], detalhes
    item["vItem_cents"] = corpo["total"]["vNFTot_cents"] = 108662
    detalhes = _recusa_ou_nada(corpo)
    assert [d["esperado"] for d in detalhes if d.get("tag") == "vItem"] == [109162]


def _recusa_ou_nada(corpo: dict) -> list[dict]:
    try:
        _aceito(corpo)
    except ErroDeCliente as erro:
        return erro.extras["detalhes"]
    return []


def test_vitem_soma_o_ibs_e_a_cbs_monofasicos() -> None:
    from decimal import Decimal as D

    from app.nfe.totais import valor_item

    mono = {"vTotIBSMonoItem": D("1.10"), "vTotCBSMonoItem": D("2.20")}
    det = {"prod": {"vProd": D(100)}, "imposto": {"IBSCBS": {"gIBSCBSMono": mono}}}
    assert valor_item(det) == D(100)
    assert valor_item(det, com_ibs_cbs=True) == D("103.30")


# ------------------------------------------------------------------ 02: vNFTot e pagamento


def test_ONB_R27_02_a_pagamento_do_total_com_os_tributos_dispensa_troco() -> None:
    corpo = _pedido([_item(E1)])
    assert corpo["total"]["vNF_cents"] == 100000 and corpo["total"]["vNFTot_cents"] == 108610
    assert "vTroco_cents" not in corpo["pag"]
    _aceito(corpo)


@pytest.mark.parametrize(
    ("campo", "valor", "esperado"),
    [
        pytest.param("vNFTot_cents", 100000, 108610, id="ONB-R27-02-b"),
        pytest.param("vNF_cents", 108610, 100000, id="ONB-R27-02-c"),
    ],
)
def test_total_errado_e_recusado(campo, valor, esperado) -> None:
    corpo = _pedido([_item(E1)])
    corpo["total"][campo] = valor
    detalhes = _recusa(corpo, T)
    assert [(d["esperado"], d["recebido"], d["diferenca_cents"]) for d in detalhes] == [
        (esperado, valor, valor - esperado)
    ]


def test_ONB_R27_02_d_nfce_paga_pelo_vnf_e_recusada() -> None:
    corpo = _com_pis_cofins(_pedido([_item(E1)], modelo="65"))
    corpo["pag"]["detPag"][0]["vPag_cents"] = 100000
    assert "865" in _codigos(_recusa(corpo, L, "65"))


@pytest.mark.parametrize("dh", [JANEIRO, ABRIL_27])
@pytest.mark.parametrize("pago", [1, 100000, 108609])
def test_nfe_paga_por_menos_que_o_total_e_aceita(dh, pago) -> None:
    """YA03-10 (865): "implementação futura para modelo 55" (NT 2025.002-RTC v1.62, p. 90), sem data."""
    corpo = _pedido([_item(E1)], dh)
    assert corpo["total"]["vNFTot_cents"] > pago
    corpo["pag"]["detPag"][0]["vPag_cents"] = pago
    _aceito(corpo)
    corpo["pag"]["vTroco_cents"] = 1
    assert _codigos(_recusa(corpo, L)).count("869") == 1


def test_nfe_paga_a_mais_sem_troco_continua_recusada() -> None:
    corpo = _pedido([_item(E1)])
    corpo["pag"]["detPag"][0]["vPag_cents"] += 1
    assert "866" in _codigos(_recusa(corpo, L))


def _nfce_dois_itens(troco: int | None = 1015) -> dict:
    itens = [
        _item((8283, 1491, 6792, 706, 3, 3, 8995), 1),
        _item((18404, 3313, 15091, 1570, 8, 8, 19990), 2),
    ]
    corpo = _com_pis_cofins(_pedido(itens, modelo="65"))
    assert corpo["total"]["vNF_cents"] == 26687 and corpo["total"]["vNFTot_cents"] == 28985
    corpo["pag"] = {
        "detPag": [
            {"tPag": "01", "vPag_cents": 15000},
            {"tPag": "20", "vPag_cents": 15000},
        ]
    }
    if troco is not None:
        corpo["pag"]["vTroco_cents"] = troco
    return corpo


def test_ONB_R27_02_e_nfce_com_troco_sobre_o_vnftot(certificado) -> None:
    raiz = _xml_no_xsd(_nfce_dois_itens(), certificado, "65")
    assert _texto(raiz, "pag/vTroco") == "10.15"


@pytest.mark.parametrize(
    ("troco", "rejeicao"),
    [
        pytest.param(None, "866", id="ONB-R27-02-f"),
        pytest.param(3313, "869", id="ONB-R27-02-g"),
    ],
)
def test_nfce_com_troco_errado(troco, rejeicao) -> None:
    detalhes = _recusa(_nfce_dois_itens(troco), L, "65")
    assert rejeicao in _codigos(detalhes)
    if troco is not None:
        assert [d["esperado"] for d in detalhes] == ["10.15"]


@pytest.mark.parametrize("modelo", ["55", "65"])
def test_ONB_R27_02_h_sem_vitem_e_vnftot_aceita_com_aviso(modelo) -> None:
    corpo = _sem_v_item(_com_pis_cofins(_pedido([_item(E1)], modelo=modelo)))
    _aceito(corpo, modelo)
    avisos = avisos_do_pedido(PedidoV2In.model_validate(corpo))
    assert [(a.codigo, a.item) for a in avisos] == [
        ("VITEM_NAO_INFORMADO", 1),
        ("VNFTOT_NAO_INFORMADO", None),
    ]
    for aviso in avisos:
        assert aviso.obrigatorio_desde == date(2027, 4, 26)
        assert aviso.obrigatorio_desde_homologacao == date(2027, 3, 29)
        assert "26/04/2027" in aviso.mensagem and "29/03/2027" in aviso.mensagem
    corpo["dhEmi"] = "2027-01-01T00:00:00-03:00"
    assert avisos_do_pedido(PedidoV2In.model_validate(corpo)) == avisos
    corpo["dhEmi"] = VIRADA_VESPERA
    assert avisos_do_pedido(PedidoV2In.model_validate(corpo)) == []


def test_vnftot_zero_sem_vitem_tambem_avisa() -> None:
    corpo = _simples(cAtivSN="01")
    corpo["total"]["vNFTot_cents"] = 0
    _aceito(corpo)
    avisos = avisos_do_pedido(PedidoV2In.model_validate(corpo))
    assert [a.codigo for a in avisos] == ["VNFTOT_NAO_INFORMADO"]


def test_ONB_R27_02_i_em_26_04_2027_a_falta_e_recusada() -> None:
    regras = _codigos(_recusa(_sem_v_item(_pedido([_item(E1)], ABRIL_26)), L))
    assert "1137" in regras and "1004" in regras


def test_nota_completa_nao_tem_aviso() -> None:
    assert avisos_do_pedido(PedidoV2In.model_validate(_pedido([_item(E1)]))) == []


# ------------------------------------------------------------------ 03: PIS e COFINS


def test_ONB_R27_03_a_sem_pis_e_cofins_em_2027(certificado) -> None:
    raiz = _xml_no_xsd(_pedido([_item(E1)]), certificado)
    assert raiz.find(f".//{NS}PIS") is None and raiz.find(f".//{NS}COFINS") is None
    assert _texto(raiz, "ICMSTot/vPIS") == _texto(raiz, "ICMSTot/vCOFINS") == "0.00"


def test_ONB_R27_03_b_em_2026_a_falta_e_recusada() -> None:
    corpo = _de_2026(100000, VIRADA_VESPERA)
    for tributo in ("PIS", "COFINS"):
        del corpo["itens"][0][tributo]
    regras = _codigos(_recusa(corpo, L))
    assert "745" in regras and "748" in regras


def test_ONB_R27_03_c_simples_com_cst_49_zerado_continua_aceito() -> None:
    _aceito(_simples())


def test_ONB_R27_03_d_so_o_pis_em_2027() -> None:
    corpo = _pedido([_item(E1, PIS={"CST": "07"})])
    _aceito(corpo)


@pytest.mark.parametrize("dh", [VIRADA_VESPERA, JANEIRO])
def test_ONB_R27_03_e_nfce_sem_pis_e_cofins_como_hoje(dh) -> None:
    corpo = _simples(None, dh, modelo="65")
    for tributo in ("PIS", "COFINS"):
        del corpo["itens"][0][tributo]
    _aceito(corpo, "65")


# ------------------------------------------------------------------ 04: tpRegimeIBSCBS


@pytest.mark.parametrize("modelo", ["55", "65"])
@pytest.mark.parametrize("crt", ["1", "2"])
def test_ONB_R27_04_a_optante_pelo_regime_regular(crt, modelo, certificado) -> None:
    corpo = _por_fora(crt, modelo=modelo)
    raiz = _xml_no_xsd(corpo, certificado, modelo)
    emit = raiz.find(f".//{NS}emit")
    tags = [etree.QName(e).localname for e in emit]
    assert tags[tags.index("CRT") + 1] == "tpRegimeIBSCBS"
    assert emit.findtext(f"{NS}tpRegimeIBSCBS") == "1"


@pytest.mark.parametrize(
    ("crt", "regime", "esperado"),
    [
        pytest.param("1", "2", ["1"], id="ONB-R27-04-b"),
        pytest.param("2", "4", ["1"], id="ONB-R27-04-b-crt2"),
        pytest.param("3", "1", ["2", "3", "4"], id="ONB-R27-04-c"),
        pytest.param("4", "1", "ausente", id="ONB-R27-04-d-1"),
        pytest.param("4", "3", "ausente", id="ONB-R27-04-d-3"),
    ],
)
@pytest.mark.parametrize("dh", [c.DH_EMISSAO, JANEIRO])
def test_regime_fora_do_crt_e_recusado_em_qualquer_data(crt, regime, esperado, dh) -> None:
    corpo = _simples(None, dh, crt=crt)
    if crt == "3":
        corpo["itens"][0]["ICMS"] = {"orig": "0", "CST": "41"}
    corpo["emitente"]["tpRegimeIBSCBS"] = regime
    detalhes = [d for d in _recusa(corpo, L) if d.get("tag") == "emit/tpRegimeIBSCBS"]
    assert [(d["esperado"], d["recebido"]) for d in detalhes] == [(esperado, regime)]


@pytest.mark.parametrize("regime", ["2", "3", "4"])
def test_regime_normal_com_opcao_pendente(regime) -> None:
    corpo = _pedido([_item(E1, cAtivSN="01")])
    corpo["emitente"]["tpRegimeIBSCBS"] = regime
    _aceito(corpo)
    corpo["itens"][0]["IBSCBS"]["gTribSN"] = copy.deepcopy(TRIB_SN)
    corpo["total"]["IBSCBSTot"]["gTribSN"] = {"vIBSSN_cents": 10, "vCBSSN_cents": 900}
    if regime == "4":
        assert "gTribSN" in _codigos(_recusa(corpo, L))
        return
    if regime == "3":
        # Excesso de sublimite pendente: o gTribSN leva só o gCBSSN (NT 2026.005 v1.01, 2.3, tabela da p. 6).
        assert [d["tag"] for d in _recusa(corpo, L)] == ["IBSCBS/gTribSN/gIBSSN"]
        corpo["itens"][0]["IBSCBS"]["gTribSN"].pop("gIBSSN")
        corpo["total"]["IBSCBSTot"]["gTribSN"]["vIBSSN_cents"] = 0
    _aceito(corpo)


def test_ONB_R27_04_e_e_06_h_gibscbs_sem_a_opcao_e_recusado() -> None:
    detalhes = _recusa(_por_fora(regime=None), L)
    assert [d["tag"] for d in detalhes] == ["IBSCBS/gIBSCBS"]
    assert "NT 2026.005 v1.01, 2.3" in detalhes[0]["regra"]


def test_optante_pelo_regime_regular_sem_o_gibscbs_e_recusado() -> None:
    """UB13-30 (1022): a exceção 2 é só do CRT 1 **sem** o `tpRegimeIBSCBS`."""
    corpo = _simples()
    corpo["emitente"]["tpRegimeIBSCBS"] = "1"
    assert "1022" in _codigos(_recusa(corpo, L))


# ------------------------------------------------------------------ 05: cAtivSN


@pytest.mark.parametrize("codigo", ["01", "02", "03", "04", "90"])
def test_ONB_R27_05_a_codigo_de_atividade_no_produto(codigo, certificado) -> None:
    raiz = _xml_no_xsd(_simples(cAtivSN=codigo), certificado)
    assert _texto(raiz, "det/prod/cAtivSN") == codigo


def test_ONB_R27_05_b_codigo_fora_da_lista_mostra_a_lista() -> None:
    with pytest.raises(ValidationError) as exc:
        PedidoV2In.model_validate(_simples(cAtivSN="05"))
    assert "'01', '02', '03', '04' or '90'" in str(exc.value)


@pytest.mark.parametrize(
    "corpo",
    [
        pytest.param(lambda: _pedido([_item(E1, cAtivSN="01")]), id="ONB-R27-05-c"),
        pytest.param(lambda: _simples(None, crt="4", cAtivSN="01"), id="ONB-R27-05-e"),
    ],
)
def test_codigo_de_atividade_fora_do_simples_e_recusado(corpo) -> None:
    detalhes = _recusa(corpo(), L)
    assert [(d["item"], d["tag"]) for d in detalhes] == [(1, "prod/cAtivSN")]


def test_ONB_R27_05_d_sem_o_codigo_aceita_com_aviso() -> None:
    corpo = _simples()
    _aceito(corpo)
    avisos = avisos_do_pedido(PedidoV2In.model_validate(corpo))
    assert ("CATIVSN_NAO_INFORMADO", 1, None) in [
        (a.codigo, a.item, a.obrigatorio_desde) for a in avisos
    ]
    corpo["itens"][0]["cAtivSN"] = "01"
    avisos = avisos_do_pedido(PedidoV2In.model_validate(corpo))
    assert "CATIVSN_NAO_INFORMADO" not in [a.codigo for a in avisos]


# ------------------------------------------------------------------ 06: IBSCBS pelo CRT


@pytest.mark.parametrize("modelo", ["55", "65"])
def test_ONB_R27_06_a_simples_so_com_o_cst(modelo, certificado) -> None:
    raiz = _xml_no_xsd(_simples(modelo=modelo), certificado, modelo)
    assert _texto(raiz, "IBSCBS/cClassTrib") == "000001"


@pytest.mark.parametrize("modelo", ["55", "65"])
@pytest.mark.parametrize("dh", [JANEIRO, ABRIL_27])
def test_ONB_R27_06_b_mei_sem_o_grupo(dh, modelo) -> None:
    corpo = _simples(None, dh, crt="4", modelo=modelo)
    _aceito(corpo, modelo)
    assert avisos_do_pedido(PedidoV2In.model_validate(corpo)) == []


def test_ONB_R27_06_c_simples_sem_vnftot_em_27_04_2027() -> None:
    regras = _codigos(_recusa(_simples(dh=ABRIL_27), L))
    assert "1004" in regras and "1137" not in regras


def test_ONB_R27_06_c_vnftot_zero_sem_vitem_nao_contorna_a_1004() -> None:
    corpo = _simples(dh=ABRIL_27)
    corpo["total"]["vNFTot_cents"] = 0
    assert "1004" in _codigos(_recusa(corpo, L))


@pytest.mark.parametrize("modelo", ["55", "65"])
def test_ONB_R27_06_f_simples_completo_em_27_04_2027(modelo) -> None:
    _aceito(_simples(dh=ABRIL_27, completo=True, modelo=modelo), modelo)


@pytest.mark.parametrize("ibscbs", [SO_CST, {**SO_CST, "gTribSN": TRIB_SN}])
def test_ONB_R27_06_d_mei_com_o_grupo_e_recusado(ibscbs) -> None:
    detalhes = _recusa(_simples(ibscbs, crt="4"), L)
    assert [d["tag"] for d in detalhes] == ["IBSCBS"]
    assert "NT 2026.005 v1.01, 2.3" in detalhes[0]["regra"]


def test_ONB_R27_06_e_simples_com_gtribsn() -> None:
    _aceito(_simples({**SO_CST, "gTribSN": TRIB_SN}))


@pytest.mark.parametrize("modelo", ["55", "65"])
def test_ONB_R27_06_g_16_a_simples_completo_na_ordem_do_leiaute(modelo, certificado) -> None:
    corpo = _simples({**SO_CST, "gTribSN": TRIB_SN}, modelo=modelo, completo=True, cAtivSN="01")
    raiz = _xml_no_xsd(corpo, certificado, modelo)
    assert _texto(raiz, "gTribSN/gCBSSN/vCBSSN") == "9.00"
    assert _texto(raiz, "total/vNFTot") == "1000.00"
    assert avisos_do_pedido(PedidoV2In.model_validate(corpo)) == []


def test_simples_com_excesso_de_sublimite_informa_a_cbs_zerada() -> None:
    """CRT 2 sem a opção (NT 2026.005, 2.3): `gIBSCBS` com a CBS de alíquota zero."""
    _aceito(_por_fora("2", None, p_cbs=0))
    detalhes = _recusa(_por_fora("2", None), L)
    assert [(d["tag"], d["esperado"]) for d in detalhes] == [("IBSCBS/gIBSCBS/gCBS/pCBS", 0)]


@pytest.mark.parametrize("crt", ["1", "3"])
def test_gtribsn_de_quem_recolhe_pelo_regime_regular_e_recusado(crt) -> None:
    corpo = _por_fora() if crt == "1" else _pedido([_item(E1)])
    corpo["itens"][0]["IBSCBS"]["gTribSN"] = copy.deepcopy(TRIB_SN)
    detalhes = _recusa(corpo, L)
    assert [d["tag"] for d in detalhes] == ["IBSCBS/gTribSN"]


def test_gtribsn_com_cst_620_e_recusado() -> None:
    detalhes = _recusa(_simples({"CST": "620", "cClassTrib": "620001", "gTribSN": TRIB_SN}), L)
    assert "CST 620" in _codigos(detalhes)


@pytest.mark.parametrize(("crt", "ibscbs"), [("4", SO_CST), ("1", None)])
def test_tabela_do_simples_nao_vale_em_2026_nem_na_devolucao(crt, ibscbs) -> None:
    corpo = _simples(ibscbs, crt=crt) if ibscbs else _por_fora(crt, None)
    devolucao = {**corpo, "finNFe": "4", "NFref": [{"refNFe": c.chave(c.CNPJ_FORNECEDOR, 321)}]}
    devolucao["pag"] = {"detPag": [{"tPag": "90", "vPag_cents": 0}]}
    # Devolve-se ao fornecedor, que é contribuinte: a não contribuinte o CSOSN 900 é recusado (600).
    devolucao["destinatario"] = {**corpo["destinatario"], "indIEDest": "1", "IE": "1098765432"}
    devolucao["itens"] = copy.deepcopy(corpo["itens"])
    devolucao["itens"][0]["CFOP"] = "5202"
    devolucao["itens"][0]["ICMS"] = {"orig": "0", "CSOSN": "900"}
    _aceito(devolucao)
    if crt == "4":
        _aceito({**corpo, "dhEmi": VIRADA_VESPERA})


# ------------------------------------------------------------------ 07: tolerância


def test_ONB_R27_07_b_dois_centavos_a_mais_na_cbs() -> None:
    detalhes = _recusa(_pedido([_item((4603, 829, 3774, 394, 2, 2, 5001))]), I)
    assert [(d["tag"], d["esperado"], d["recebido"]) for d in detalhes] == [
        ("IBSCBS/gIBSCBS/gCBS/vCBS", 392, 394)
    ]
    assert "1069" in detalhes[0]["regra"]


def test_sem_reducao_a_conta_usa_a_base_inteira() -> None:
    """37,75 x 10,4 % = 392,6 -> 393: 394 está na tolerância. Um centavo a menos na base daria 392, e recusaria."""
    _aceito(_pedido([_item((4604, 829, 3775, 394, 2, 2, 5002))]))


def test_ONB_R27_07_c_meio_centavo_de_ibs_enviado_como_um() -> None:
    _aceito(_pedido([_item((1220, 220, 1000, 104, 1, 1, 1326))]))


def test_ONB_R27_07_d_conta_pela_aliquota_efetiva_da_reducao() -> None:
    # vProd 26391, ICMS 18 % 4750, base 21641; CBS 21641 x 4,16 % = 900,27; IBS 21641 x 0,02 % = 4,33
    item = _item((26391, 4750, 21641, 900, 4, 4, 27299))
    item["IBSCBS"].update(CST="200", cClassTrib="200034")
    g = item["IBSCBS"]["gIBSCBS"]
    for ente in ("gIBSUF", "gIBSMun"):
        g[ente]["gRed"] = {"pRedAliq_ppm": 600000, "pAliqEfet_ppm": 200}
    g["gCBS"]["gRed"] = {"pRedAliq_ppm": 600000, "pAliqEfet_ppm": 41600}
    corpo = _pedido([item])
    _aceito(corpo)
    # Pela alíquota cheia a CBS seria 2251: a conta é a da efetiva.
    g["gCBS"]["vCBS_cents"] = corpo["total"]["IBSCBSTot"]["gCBS"]["vCBS_cents"] = 2251
    assert [d["esperado"] for d in _recusa(corpo, I)] == [900]


def test_ONB_R27_07_e_total_da_cbs_e_exato() -> None:
    corpo = _pedido([_item(E4)])
    corpo["total"]["IBSCBSTot"]["gCBS"]["vCBS_cents"] = 392
    detalhes = _recusa(corpo, T)
    assert [(d["tag"], d["esperado"]) for d in detalhes] == [("IBSCBSTot/gCBS/vCBS", 393)]


@pytest.mark.parametrize(
    ("ente", "campo", "rejeicao"),
    [
        ("gIBSUF", "vIBSUF_cents", "1041"),
        ("gIBSMun", "vIBSMun_cents", "1052"),
        ("gCBS", "vCBS_cents", "1069"),
    ],
)
@pytest.mark.parametrize("desvio", [-2, -1, 1, 2])
def test_tolerancia_de_um_centavo_para_mais_e_para_menos(ente, campo, rejeicao, desvio) -> None:
    item = _item(E1)
    g = item["IBSCBS"]["gIBSCBS"]
    g[ente][campo] += desvio
    g["vIBS_cents"] = g["gIBSUF"]["vIBSUF_cents"] + g["gIBSMun"]["vIBSMun_cents"]
    item["vItem_cents"] += desvio
    corpo = _pedido([item])
    if abs(desvio) == 1:
        _aceito(corpo)
    else:
        detalhes = _recusa(corpo, I)
        assert len(detalhes) == 1 and rejeicao in detalhes[0]["regra"]


def test_conta_desconta_diferimento_devolucao_e_reducao_da_base() -> None:
    from types import SimpleNamespace as N

    from app.rtc import nfe

    def parcela(tag: str, ppm: int, valor: int, **extra: object) -> N:
        nada = {"gRed": None, "gDif": None, "gDevTrib": None}
        return N(**{f"p{tag}_ppm": ppm, f"v{tag}_cents": valor}, **(nada | extra))

    # UF: (10000 - 1000) x 10 % = 900 - 100 = 800; Mun: 900 - 50 = 850; CBS: (10000 - 2000) x 10 % = 800
    g = N(
        vBC_cents=10000,
        gRedBC=N(vRedBCIBS_cents=1000, vRedBCCBS_cents=2000),
        gIBSUF=parcela("IBSUF", 100000, 800, gDif=N(vDif_cents=100)),
        gIBSMun=parcela("IBSMun", 100000, 850, gDevTrib=N(vDevTrib_cents=50)),
        vIBS_cents=1650,
        gCBS=parcela("CBS", 100000, 800),
    )
    achadas: list[tuple[str, object, object]] = []

    def conferir(credito: object = None) -> list[tuple[str, object, object]]:
        achadas.clear()
        ctx = nfe.ContextoNfe(
            modelo="55",
            emissao=date(2027, 1, 4),
            homologacao=False,
            crt="3",
            fin_nfe="1",
            cmun_emit="5208707",
            cmun_dest="5208707",
            isuf_emit=None,
        )
        nfe._Conferencia(
            lambda _codigo, **d: achadas.append((d["tag"], d["esperado"], d["recebido"])),
            1,
            N(CST="000", cClassTrib="000001", gCredPresOper=credito),
            ctx,
            ncm="22030000",
            bem_usado=None,
        )._contas(g)
        return list(achadas)

    assert conferir() == []
    g.vIBS_cents = 1649  # soma exata, sem tolerância
    assert conferir() == [("IBSCBS/gIBSCBS/vIBS", 1650, 1649)]
    # Com crédito presumido, o vIBS pode ter o desconto do indDeduzCredPres, que a tabela não traz.
    assert conferir(credito=object()) == []


# ------------------------------------------------------------------ 11: devolução

DEV_1 = (30691, 5524, 25166, 2617, 13, 13, 33334)
DEV_2 = (30690, 5525, 25167, 2618, 12, 12, 33332)


def _devolucao(numeros: tuple[int, ...], **item) -> dict:
    destino = c.devolucao()["destinatario"]
    corpo = _pedido(
        [_item(numeros, CFOP="5202", **item)],
        finNFe="4",
        indFinal="0",
        destinatario=destino,
        NFref=[{"refNFe": c.chave(c.CNPJ_FORNECEDOR, 321)}],
    )
    corpo["pag"] = {"detPag": [{"tPag": "90", "vPag_cents": 0}]}
    # Cada campo foi repartido pelo acumulado da venda: o ICMS da parcela pode diferir da conta em um centavo.
    corpo["itens"][0]["ICMS"] = {"orig": "0", "CST": "90", "modBC": "3"}
    corpo["itens"][0]["ICMS"] |= {"vBC_cents": numeros[0], "pICMS_ppm": 180000}
    corpo["itens"][0]["ICMS"] |= {"vICMS_cents": numeros[1]}
    return corpo


@pytest.mark.parametrize(
    "numeros",
    [
        pytest.param(DEV_1, id="ONB-R27-11-a-11-e"),
        pytest.param(DEV_2, id="ONB-R27-11-b"),
        pytest.param(DEV_1, id="ONB-R27-11-c"),
    ],
)
def test_devolucao_parcial_do_e2_em_tres_vezes(numeros) -> None:
    corpo = _devolucao(numeros)
    assert corpo["total"]["vNFTot_cents"] > 0 and corpo["pag"]["detPag"][0]["vPag_cents"] == 0
    detalhes = _recusa_ou_nada(corpo)
    assert detalhes == []


def test_ONB_R27_11_c_as_tres_devolucoes_somam_a_venda() -> None:
    assert tuple(sum(x) for x in zip(DEV_1, DEV_2, DEV_1, strict=True)) == E2


@pytest.mark.parametrize("com_pis_cofins", [True, False])
def test_ONB_R27_11_d_devolucao_em_2027_de_nota_de_2026(com_pis_cofins) -> None:
    corpo = c.devolucao()
    corpo["dhEmi"] = JANEIRO
    if not com_pis_cofins:
        for tributo in ("PIS", "COFINS"):
            del corpo["itens"][0][tributo]
    assert "IBSCBS" not in corpo["itens"][0]
    _aceito(corpo)


# ------------------------------------------------------------------ 13: total zero informado


def test_ONB_R27_13_a_difal_zerado_sem_o_grupo_no_item(certificado) -> None:
    corpo = _pedido([_item(E1)])
    corpo["total"] |= {
        "vFCPUFDest_cents": 0,
        "vICMSUFDest_cents": 0,
        "vICMSUFRemet_cents": 0,
    }
    raiz = _xml_no_xsd(corpo, certificado)
    assert raiz.find(f".//{NS}vICMSUFDest") is None


def test_ONB_R27_13_b_ibscbstot_zerado_no_simples(certificado) -> None:
    corpo = _simples()
    corpo["total"]["IBSCBSTot"] = _ibscbs_tot(0, 0, 0, 0)
    raiz = _xml_no_xsd(corpo, certificado)
    assert [etree.QName(e).localname for e in raiz.find(f".//{NS}IBSCBSTot")] == ["vBCIBSCBS"]


def test_ONB_R27_13_c_um_centavo_sem_o_grupo_diverge() -> None:
    corpo = _pedido([_item(E1)])
    corpo["total"]["vICMSUFDest_cents"] = 1
    detalhes = _recusa(corpo, T)
    assert [(d["tag"], d["recebido"], d["diferenca_cents"]) for d in detalhes] == [
        ("vICMSUFDest", 1, 1)
    ]


# ------------------------------------------------------------------ 14: CBS de 2027


def _e2_a_9_por_cento(**extra) -> dict:
    """75499 x 9 % = 6795 (6794,91); vItem = 92072 + 6795 + 76 = 98943."""
    item = _item((92072, 16573, 75499, 6795, 38, 38, 98943), **extra)
    item["IBSCBS"]["gIBSCBS"]["gCBS"]["pCBS_ppm"] = 90000
    return _pedido([item])


def test_ONB_R27_14_b_cbs_de_9_por_cento_e_recusada() -> None:
    detalhes = _recusa(_e2_a_9_por_cento(), L)
    assert len(detalhes) == 1 and "1037" in detalhes[0]["regra"]
    assert "104000" in str(detalhes[0]["esperado"])


@pytest.mark.parametrize("fin", ["2", "4"])
def test_ONB_R27_14_c_complementar_e_devolucao_sem_conferencia_da_aliquota(fin) -> None:
    corpo = _e2_a_9_por_cento(CFOP="5202" if fin == "4" else "5102")
    corpo["finNFe"] = fin
    corpo["NFref"] = [{"refNFe": c.chave(corpo["emitente"]["cnpj"], 7)}]
    if fin == "4":
        corpo["pag"] = {"detPag": [{"tPag": "90", "vPag_cents": 0}]}
    _aceito(corpo)


def test_ONB_R27_14_cbs_por_ato_so_do_ano_publicado() -> None:
    aliquota = cbs_fixada_por_ato(2027)
    assert aliquota is not None and str(aliquota.valor) == "10.4"
    arquivo = RAIZ / aliquota.fonte
    assert hashlib.sha256(arquivo.read_bytes()).hexdigest() == aliquota.fonte_sha256
    assert cbs_fixada_por_ato(2026) is None and cbs_fixada_por_ato(2028) is None


# ------------------------------------------------------------------ 16 e as fontes


def test_ONB_R27_16_fontes_de_2027_no_manifesto_com_o_hash() -> None:
    fontes = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))["fontes"]
    por_arquivo = {f["arquivo"]: f for f in fontes if "arquivo" in f}
    arquivos = sorted((RAIZ / "sources/oficiais/nfe-2027-2026-12-22").iterdir())
    assert len(arquivos) == 3
    for arquivo in arquivos:
        fonte = por_arquivo[arquivo.relative_to(RAIZ).as_posix()]
        assert hashlib.sha256(arquivo.read_bytes()).hexdigest() == fonte["sha256"]


def test_toda_vigencia_cita_uma_fonte_do_manifesto() -> None:
    ids = (RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8")
    for nome in vigencias.__all__:
        vigencia = getattr(vigencias, nome)
        if isinstance(vigencia, vigencias.Vigencia):
            codigo = vigencia.fonte.split("(F-")[-1].split(")")[0]
            assert f"F-{codigo}" in ids, nome
    assert simples_nfe.NT_SIMPLES == "NT 2026.005 v1.01"


# ------------------------------------------------------------------ pela rota


async def _emitir(cliente, tenant, corpo: dict, modelo: str = "nfe"):
    return await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )


async def test_ONB_R27_02_h_e_05_d_avisos_na_resposta_e_na_repeticao(
    cliente, tenant_pronto
) -> None:
    corpo = _simples()
    corpo["referencia"] = uuid.uuid4().hex
    primeira = await _emitir(cliente, tenant_pronto, corpo)
    assert primeira.status_code == 201, primeira.text
    assert primeira.json()["estado"] == "autorizado"
    avisos = primeira.json()["avisos"]
    assert [a["codigo"] for a in avisos] == ["CATIVSN_NAO_INFORMADO", "VNFTOT_NAO_INFORMADO"]
    assert avisos[1]["obrigatorio_desde"] == "2027-04-26"
    repetida = await _emitir(cliente, tenant_pronto, corpo)
    assert repetida.json()["avisos"] == avisos
    consulta = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}", headers=tenant_pronto["cabecalho"]
    )
    assert consulta.json()["avisos"] == []


@pytest.mark.parametrize(
    ("dh", "avisa"),
    [
        ("2027-01-01T00:00:00-03:00", True),
        ("2027-02-28T23:59:00-03:00", True),
        ("2027-03-01T02:59:00+00:00", True),
        ("2027-03-01T00:00:00-03:00", False),
    ],
)
@pytest.mark.parametrize("modelo", ["55", "65"])
async def test_total_com_tributo_de_teste_avisa_na_emissao_na_repeticao_e_na_consulta(
    cliente, tenant_pronto, modelo, dh, avisa
) -> None:
    """Comunicado RFB/CGIBS de 23/12/2026, itens 1 e 3.2: destaque de teste até 28/02/2027. O total não muda."""
    rota = {"55": "nfe", "65": "nfce"}[modelo]
    corpo = _com_pis_cofins(_pedido([_item(E1)], dh, modelo=modelo))
    corpo["referencia"] = uuid.uuid4().hex
    emitida = await _emitir(cliente, tenant_pronto, corpo, rota)
    assert emitida.status_code == 201, emitida.text
    avisos = emitida.json()["avisos"]
    assert [(a["codigo"], a["tag"]) for a in avisos] == [
        ("TOTAL_COM_CBS_IBS_DE_TESTE", "total/vNFTot")
    ] * avisa
    base = f"/v2/{rota}/documentos/{corpo['referencia']}"
    lida = (await cliente.get(base, headers=tenant_pronto["cabecalho"])).json()["avisos"]
    comuns = ("codigo", "mensagem", "fonte")
    assert lida == [{campo: a[campo] for campo in comuns} for a in avisos]
    for aviso in lida:
        assert "não há cobrança de CBS e IBS até 28/02/2027" in aviso["mensagem"]
        assert "vNF, R$ 1000,00" in aviso["mensagem"]
        assert ("rejeição 865" in aviso["mensagem"]) is (modelo == "65")
        assert "23/12/2026" in aviso["fonte"] and "itens 1 e 3.2" in aviso["fonte"]
        # A NT da NF-e já foi ajustada ao adiamento e continua somando: não há mudança a anunciar.
        assert "NT 2025.002-RTC v1.62, p. 7, observação 2" in aviso["fonte"]
        assert "pode mudar" not in aviso["mensagem"] and "ajuste" not in aviso["fonte"]
    repetida = await _emitir(cliente, tenant_pronto, corpo, rota)
    assert (repetida.status_code, repetida.json()["avisos"]) == (200, avisos)
    xml = await cliente.get(f"{base}/xml", headers=tenant_pronto["cabecalho"])
    raiz = etree.fromstring(xml.content)
    assert _texto(raiz, "total/vNFTot") == "1086.10"
    outra = await tenant_com_escopo(cliente)
    alheia = await cliente.get(base, headers=outra["cabecalho"])
    assert alheia.status_code == 404 and "avisos" not in alheia.json()


async def test_simples_sem_tributo_no_total_nao_tem_o_aviso(cliente, tenant_pronto) -> None:
    """O Simples não destaca: o total é o preço, e não há o que avisar."""
    corpo = _simples({**SO_CST, "gTribSN": TRIB_SN}, completo=True, cAtivSN="01")
    corpo["referencia"] = uuid.uuid4().hex
    emitida = await _emitir(cliente, tenant_pronto, corpo)
    assert emitida.status_code == 201, emitida.text
    assert emitida.json()["avisos"] == []


@pytest.mark.parametrize("modelo", ["55", "65"])
def test_aviso_do_vitem_diz_que_o_total_maior_nao_e_o_valor_a_cobrar(modelo) -> None:
    corpo = _sem_v_item(_com_pis_cofins(_pedido([_item(E1)], modelo=modelo)))
    for dh, transicao in (
        ("2027-02-28T23:59:00-03:00", True),
        ("2027-03-01T00:00:00-03:00", False),
    ):
        corpo["dhEmi"] = dh
        avisos = avisos_do_pedido(PedidoV2In.model_validate(corpo))
        assert len(avisos) == 2
        for aviso in avisos:
            assert ("o valor a cobrar é o vNF" in aviso.mensagem) is transicao


async def test_nota_de_2026_responde_sem_aviso(cliente, tenant_pronto) -> None:
    corpo = c.venda_interna()
    corpo["referencia"] = uuid.uuid4().hex
    resposta = await _emitir(cliente, tenant_pronto, corpo)
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["avisos"] == []
