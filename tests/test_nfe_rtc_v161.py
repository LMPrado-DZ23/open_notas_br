"""NT 2025.002-RTC v1.61 (com a v1.60) e PL 010i: o diff contra a v1.53, regra a regra.

Fonte: `sources/oficiais/nfe-rtc-v161-2026-12-14/` (manifesto `F-NFE-NT-2025-002-RTC-V1-61` e
`F-XSD-NFE-PL-010I-V1-02`). Regra com data de vigência tem um teste no dia anterior e outro no dia da entrada, em
produção e em homologação. Cada teste falha se a regra (ou o campo) for removido.
"""

from __future__ import annotations

import hashlib
import zipfile
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest
from app.certificates.cofre import CertificadoA1
from app.contrato_v2 import regras_rtc
from app.contrato_v2.pedido import CAPACIDADES, PedidoV2In, converter
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.schemas import raiz_schemas
from app.nfe import totais
from app.nfe.assinatura import assinar_nfe
from app.nfe.base import digito_verificador
from app.nfe.validacao import validar_xsd
from app.rtc import nfe as rtc_nfe
from lxml import etree

from tests import nfe_conteudo_comum as c
from tests.test_fase2_certificado import SENHA, gerar_pfx

RAIZ = Path(__file__).resolve().parent.parent
PASTA = RAIZ / "sources/oficiais/nfe-rtc-v161-2026-12-14"
#: Pacote instalado desde 22/12/2026: a v1.03 (`F-XSD-NFE-PL-010I-V1-03`).
PACOTE = RAIZ / "sources/oficiais/nfe-2027-2026-12-22/pl-010i-v1.03.zip"
NS = "{http://www.portalfiscal.inf.br/nfe}"
R = CodigoErro.REGRA_LEIAUTE
T = CodigoErro.TOTAL_DIVERGENTE
NDPI = "2026" + "0000000001"
NDPI += digito_verificador(NDPI)


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


# ------------------------------------------------------------------ fonte e schemas


def test_pacote_pl_010i_instalado_e_o_do_zip_byte_a_byte():
    """Os XSD alterados e os novos de evento são os bytes do PL 010i v1.03 versionado (sem normalização)."""
    with zipfile.ZipFile(PACOTE) as pacote:
        for nome in pacote.namelist():
            if not nome.endswith(".xsd"):
                continue
            pasta = "nfe-4.00" if "/NFe/" in nome else "nfe-eventos-rtc-1.00"
            instalado = raiz_schemas() / pasta / nome.rsplit("/", 1)[1]
            assert instalado.read_bytes() == pacote.read(nome), nome


def test_pacote_e_ntes_tem_o_hash_do_manifesto():
    import yaml

    fontes = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))["fontes"]
    por_arquivo = {f["arquivo"]: f for f in fontes if "arquivo" in f}
    for arquivo in PASTA.iterdir():
        fonte = por_arquivo[f"sources/oficiais/nfe-rtc-v161-2026-12-14/{arquivo.name}"]
        assert hashlib.sha256(arquivo.read_bytes()).hexdigest() == fonte["sha256"]
        assert fonte["data_acesso"] == "2026-12-14" and fonte["url_pagina"].startswith(
            "https://www.nfe.fazenda.gov.br/portal/"
        )


# ------------------------------------------------------------------ montagem de pedido


def _converter(corpo: dict, modelo: str = "55"):
    return converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo)


def _recusa(corpo: dict, modelo: str = "55") -> ErroDeCliente:
    with pytest.raises(ErroDeCliente) as exc:
        _converter(corpo, modelo)
    return exc.value


def _regras(erro: ErroDeCliente) -> str:
    return str(erro.extras["detalhes"])


def _ibs(dh: str = c.DH_EMISSAO, ambiente: str = "simulacao") -> dict:
    corpo = c.com_ibs_cbs()
    corpo["dhEmi"] = dh
    corpo["ambiente"] = ambiente
    return c.ibs_cbs_no_ano(corpo, int(dh[:4]))


def _com_v_item(corpo: dict) -> dict:
    """`vItem`, `vNFTot` e pagamento: em 2027 somam o IBS (0,10) e a CBS (10,40) ao preço de 100,00 (NT 2026.008)."""
    total = 11050 if corpo["dhEmi"] >= "2027" else 10000
    corpo["itens"][0]["vItem_cents"] = corpo["total"]["vNFTot_cents"] = total
    corpo["pag"]["detPag"][0]["vPag_cents"] = total
    return corpo


def test_novos_campos_da_etapa_1_saem_no_xml_e_validam_no_pl_010i(certificado):
    """indBemMovelUsado 2, gRedBC, indTransicao408, competApur, dPerda, xDecPag, nDPI, vItem e vNFTot."""
    corpo = _com_v_item(_ibs())
    item = corpo["itens"][0]
    item["indBemMovelUsado"] = "2"
    item["nDPI"] = NDPI
    item["II"] = {"vBC_cents": 0, "vDespAdu_cents": 0, "vII_cents": 0, "vIOF_cents": 0}
    g = item["IBSCBS"]["gIBSCBS"]
    g["gRedBC"] = {"vRedBCIBS_cents": 100}
    g["gCBS"]["indTransicao408"] = "1"
    xml = c.gerar(corpo, "55")
    assert validar_xsd(assinar_nfe(xml, certificado)) is None
    raiz = etree.fromstring(xml)
    for tag in ("indBemMovelUsado", "nDPI", "gRedBC", "indTransicao408", "vItem", "vNFTot"):
        assert raiz.find(f".//{NS}{tag}") is not None, tag


def test_grupos_com_campos_novos_validam_no_pl_010i(certificado):
    texto = next(
        e.get("value")
        for e in etree.parse(str(raiz_schemas() / "nfe-4.00/DFeTiposBasicos_v1.00.xsd")).iter()
        if e.tag.endswith("enumeration") and (e.get("value") or "").startswith("Declaro, para")
    )
    # cClassTrib 410026 exige o estorno (UB116-20) e veda o gIBSCBS; bem móvel usado dispensa o ind_gCredPresOper
    # (UB120-20) e o cCredPres 04 se apropria via NF, para os dois tributos e com a declaração de pagamento.
    corpo = _ibs()
    item = corpo["itens"][0]
    item["indBemMovelUsado"] = "1"
    credito = {"pCredPres_ppm": 0, "vCredPres_cents": 0}
    item["IBSCBS"] = {
        "CST": "410",
        "cClassTrib": "410026",
        "indDoacao": "1",
        "gEstornoCred": {"vIBSEstCred_cents": 0, "vCBSEstCred_cents": 0, "dPerda": "2026-12-01"},
        "gCredPresOper": {
            "vBCCredPres_cents": 0,
            "cCredPres": "04",
            "xDecPag": texto,
            "gIBSCredPres": credito,
            "gCBSCredPres": credito,
        },
    }
    corpo["total"]["IBSCBSTot"] = {
        "vBCIBSCBS_cents": 0,
        "gEstornoCred": {"vIBSEstCred_cents": 0, "vCBSEstCred_cents": 0},
    }
    xml = c.gerar(corpo, "55")
    assert validar_xsd(assinar_nfe(xml, certificado)) is None
    for tag in ("dPerda", "xDecPag"):
        assert etree.fromstring(xml).find(f".//{NS}{tag}") is not None


def _transf_cred(**grupo) -> dict:
    corpo = _ibs()
    ibscbs = corpo["itens"][0]["IBSCBS"]
    ibscbs.pop("gIBSCBS")  # `gTransfCred` é alternativa do `gIBSCBS` no XSD
    ibscbs["gTransfCred"] = grupo
    corpo["total"]["IBSCBSTot"] = {"vBCIBSCBS_cents": 0}
    return corpo


def test_transf_cred_com_competapur_valida_no_pl_010i(certificado, monkeypatch):
    """Só a montagem e o XSD: pelo pedido o grupo é recusado, porque só existe em nota de débito ou de crédito
    (UB13-44 com o CST da venda, UB14-60 com o 800), que o motor não emite."""
    assert "UB13-44" in _regras(
        _recusa(_transf_cred(competApur="2026-11", vIBS_cents=0, vCBS_cents=0))
    )
    monkeypatch.setattr(rtc_nfe, "conferir_item", lambda *_args, **_kwargs: None)
    xml = c.gerar(_transf_cred(competApur="2026-11", vIBS_cents=0, vCBS_cents=0), "55")
    assert validar_xsd(assinar_nfe(xml, certificado)) is None
    assert etree.fromstring(xml).find(f".//{NS}gTransfCred/{NS}competApur").text == "2026-11"


def test_transf_cred_sem_competapur_e_recusado_pelo_xsd_do_010i():
    """Mudança não aditiva exigida pelo PL 010i: `gTransfCred/competApur` é obrigatório (UB106a)."""
    erro = _recusa(_transf_cred(vIBS_cents=0, vCBS_cents=0))
    assert erro.codigo == R and "competApur" in _regras(erro)


def test_xdecpag_fora_do_literal_e_recusado_pelo_xsd():
    """UB122a-05 (215): o literal da declaração é a enumeração do XSD."""
    corpo = _ibs()
    corpo["itens"][0]["IBSCBS"]["gCredPresOper"] = {
        "vBCCredPres_cents": 0,
        "cCredPres": "01",
        "xDecPag": "Declaro que paguei",
    }
    assert "xDecPag" in _regras(_recusa(corpo))


def test_capacidades_anunciam_vitem_e_nao_listam_mais_como_indisponivel():
    nomes = {i["capacidade"] for i in CAPACIDADES["indisponiveis"]}
    assert "vItem" not in nomes and "vNFTot" not in nomes
    assert any("vItem" in g for g in CAPACIDADES["grupos"])


# ------------------------------------------------------------------ vItem e vNFTot (VB01, W60)


def test_v_item_divergente_da_formula_vb01_10():
    corpo = _com_v_item(_ibs())
    corpo["itens"][0]["vItem_cents"] = 10001
    corpo["total"]["vNFTot_cents"] = 10001
    erro = _recusa(corpo)
    assert erro.codigo == T and "VB01-10" in _regras(erro)


def test_vnftot_e_a_soma_dos_vitem_w60_10():
    corpo = _com_v_item(_ibs())
    corpo["total"]["vNFTot_cents"] = 9999
    erro = _recusa(corpo)
    assert {
        "tag": "vNFTot",
        "esperado": 10000,
        "recebido": 9999,
        "diferenca_cents": -1,
    } in erro.extras["detalhes"]


def _internacao_com_ii(pago: int, **pag: object) -> dict:
    """II de 5,00 na internação: fica fora do `vNF` (100,00) e dentro do `vNFTot` (105,00)."""
    corpo = _com_v_item(_internacao())
    corpo["itens"][0]["vItem_cents"] = corpo["total"]["vNFTot_cents"] = 10500
    corpo["pag"] = {"detPag": [{"tPag": "01", "vPag_cents": pago}], **pag}
    return corpo


def test_pagamento_e_conferido_contra_o_vnftot_quando_informado():
    """YA03-20 e YA09-10 da v1.60, em produção desde 14/12/2026; a YA03-10 (865) é "implementação futura" no 55."""
    _converter(_internacao_com_ii(10000))
    _converter(_internacao_com_ii(10500))
    _converter(_internacao_com_ii(11000, vTroco_cents=500))
    for pago, pag, regra in (
        (10600, {}, "YA03-20"),
        (11000, {"vTroco_cents": 1000}, "YA09-10"),
    ):
        assert regra in _regras(_recusa(_internacao_com_ii(pago, **pag)))


def test_pagamento_posterior_dispensa_o_total_mas_nao_o_troco():
    """YA03-10, exceção 2: tPag 91 (pagamento posterior) pode somar menos que o total."""
    corpo = _com_v_item(_ibs())
    corpo["pag"] = {"detPag": [{"tPag": "91", "vPag_cents": 0}]}
    _converter(corpo)
    corpo["pag"] = {"detPag": [{"tPag": "01", "vPag_cents": 100}, {"tPag": "91", "vPag_cents": 0}]}
    _converter(corpo)
    corpo["pag"] = {"detPag": [{"tPag": "91", "vPag_cents": 10001}]}
    assert "YA03-20" in _regras(_recusa(corpo))


def test_valor_item_soma_os_componentes_da_formula():
    det = {
        "prod": {
            "vProd": D("100"),
            "vDesc": D("10"),
            "vFrete": D("5"),
            "vSeg": D("1"),
            "vOutro": D("2"),
        },
        "imposto": {
            "ICMS": {
                "ICMS10": {
                    "vICMSST": D("3"),
                    "vFCPST": D("1"),
                    "vICMSDeson": D("4"),
                    "indDeduzDeson": "1",
                }
            },
            "II": {"vII": D("7")},
            "IPI": {"IPITrib": {"vIPI": D("6")}},
            "PISST": {"vPIS": D("1"), "indSomaPISST": "1"},
            "COFINSST": {"vCOFINS": D("2"), "indSomaCOFINSST": "0"},
        },
        "impostoDevol": {"IPI": {"vIPIDevol": D("1")}},
    }
    # 100 - 10 - 4 + 3 + 1 + 5 + 1 + 2 + 7 + 6 + 1 + 1 (PISST somado; COFINSST não)
    assert totais.valor_item(det) == D("113")


@pytest.mark.parametrize(
    ("ambiente", "antes", "depois"),
    [("simulacao", "2027-03-28", "2027-03-29"), ("producao", "2027-04-25", "2027-04-26"),
     ("homologacao", "2027-03-28", "2027-03-29")],
)  # fmt: skip
def test_vitem_e_vnftot_obrigatorios_na_etapa_3(ambiente, antes, depois):
    """VB01-05 (1137) e W60-05 (1004): produção 26/04/2027, homologação 29/03/2027."""
    _converter(_ibs(f"{antes}T10:00:00-03:00", ambiente))
    texto = _regras(_recusa(_ibs(f"{depois}T10:00:00-03:00", ambiente)))
    assert "VB01-05" in texto and "W60-05" in texto
    _converter(_com_v_item(_ibs(f"{depois}T10:00:00-03:00", ambiente)))


# ------------------------------------------------------------------ nDPI (I07, W11-10 e W16-10 da v1.61)


def _internacao(dh: str = c.DH_EMISSAO) -> dict:
    corpo = _ibs(dh)
    item = corpo["itens"][0]
    item["nDPI"] = NDPI
    item["II"] = {"vBC_cents": 10000, "vDespAdu_cents": 0, "vII_cents": 500, "vIOF_cents": 0}
    return corpo


def test_internacao_zera_o_total_do_ii_e_tira_do_vnf():
    """W11-10 e W16-10 (exceção 4), alteradas na v1.61: com nDPI, total vII = 0 e vII fora do vNF."""
    convertido = _converter(_internacao())
    icms_tot = convertido.conteudo.total["ICMSTot"]
    assert icms_tot["vII"] == D("0.00") and icms_tot["vNF"] == D("100.00")


def test_sem_ndpi_o_ii_continua_no_total_e_no_vnf():
    corpo = _internacao()
    del corpo["itens"][0]["nDPI"]
    corpo["total"].update(vII_cents=500, vNF_cents=10500)
    corpo["pag"]["detPag"][0]["vPag_cents"] = 10500
    icms_tot = _converter(corpo).conteudo.total["ICMSTot"]
    assert icms_tot["vII"] == D("5.00") and icms_tot["vNF"] == D("105.00")


def test_ndpi_regras_da_etapa_2():
    corpo = _internacao("2027-03-21T10:00:00-03:00")
    corpo["ambiente"] = "producao"
    corpo["itens"][0]["nDPI"] = NDPI[:-1] + str((int(NDPI[-1]) + 1) % 10)
    del corpo["itens"][0]["II"]
    _converter(corpo)  # um dia antes: nem DV (I07-20) nem II (I07-30) recusam
    corpo["dhEmi"] = "2027-03-22T10:00:00-03:00"
    texto = _regras(_recusa(corpo))
    assert "I07-20" in texto and "I07-30" in texto


def test_ndpi_valido_e_modulo_11():
    assert regras_rtc.ndpi_valido(NDPI)
    assert not regras_rtc.ndpi_valido(NDPI[:-1] + str((int(NDPI[-1]) + 1) % 10))
    assert not regras_rtc.ndpi_valido("20260000")


# ------------------------------------------------------------------ regras pela data, sobre a árvore


def _det(**prod: object) -> dict:
    g = {"vBC": D("100.00"), "gCBS": {"pCBS": D("0.9")}}
    return {
        "prod": dict(prod),
        "imposto": {"IBSCBS": {"CST": "000", "cClassTrib": "000001", "gIBSCBS": g}},
    }


def _conferir(
    det: list[dict], dia: date, *, modelo="55", fin="1", ambiente="producao", vnftot=True, crt="3"
):
    erros: list[dict] = []
    ctx = regras_rtc.ContextoRtc(
        modelo=modelo,
        crt=crt,
        fin_nfe=fin,
        det=det,
        data_emissao=dia,
        ambiente=ambiente,
        vnftot_informado=vnftot,
    )
    regras_rtc.conferir(ctx, lambda codigo, **d: erros.append({"codigo": codigo, **d}))
    return " ".join(str(e.get("regra")) for e in erros)


ETAPA2 = date(2027, 3, 22)
ANTES2 = date(2027, 3, 21)
ETAPA3 = date(2027, 4, 26)
ANTES3 = date(2027, 4, 25)


def test_ub16a_10_gredbc_sem_bem_de_capital_ja_vale():
    det = _det(indBemMovelUsado="1")
    det["imposto"]["IBSCBS"]["gIBSCBS"]["gRedBC"] = {"vRedBCIBS": D("1")}
    assert "UB16a-10" in _conferir([det], date(2026, 12, 14))
    det["prod"]["indBemMovelUsado"] = "3"
    assert "UB16a-10" not in _conferir([det], date(2026, 12, 14))


def test_ub16a_20_bem_de_capital_sem_gredbc():
    det = _det(indBemMovelUsado="2")
    assert "UB16a-20" not in _conferir([det], ANTES2)
    assert "UB16a-20" in _conferir([det], ETAPA2)


@pytest.mark.parametrize(
    ("red", "regra"),
    [
        ({}, "UB16a-30"),
        ({"vRedBCIBS": D("100.01")}, "UB16b-10"),
        ({"vRedBCCBS": D("100.01")}, "UB16c-10"),
    ],
)
def test_gredbc_vazio_ou_maior_que_a_base(red, regra):
    det = _det(indBemMovelUsado="2")
    det["imposto"]["IBSCBS"]["gIBSCBS"]["gRedBC"] = red
    assert regra not in _conferir([det], ANTES2)
    assert regra in _conferir([det], ETAPA2)
    det["imposto"]["IBSCBS"]["gIBSCBS"]["gRedBC"] = {"vRedBCIBS": D("100"), "vRedBCCBS": D("100")}
    assert "UB16" not in _conferir([det], ETAPA2)


def test_ub56a_ind_transicao_408_na_nfce_e_fora_da_finalidade():
    det = _det()
    det["imposto"]["IBSCBS"]["gIBSCBS"]["gCBS"]["indTransicao408"] = "1"
    assert "UB56a" not in _conferir([det], ANTES2, modelo="65", fin="4")
    texto = _conferir([det], ETAPA2, modelo="65", fin="4")
    assert "UB56a-10" in texto and "UB56a-20" in texto
    assert "UB56a" not in _conferir([det], ETAPA2, fin="2")


def test_homologacao_usa_a_data_de_teste():
    det = _det(indBemMovelUsado="2")
    assert "UB16a-20" not in _conferir([det], date(2027, 2, 21), ambiente="homologacao")
    assert "UB16a-20" in _conferir([det], date(2027, 2, 22), ambiente="homologacao")


@pytest.mark.parametrize(
    ("perda", "regras"),
    [("2026-12-31", {"UB118a-20", "UB118a-30"}), ("2027-03-23", {"UB118a-20", "UB118a-40"}),
     ("2027-03-01", {"UB118a-20"}), ("2027-02-30", {"UB118a-20"})],
)  # fmt: skip
def test_ub118a_data_da_perda(perda, regras):
    det = _det()
    det["imposto"]["IBSCBS"]["gEstornoCred"] = {"dPerda": perda}
    assert "UB118a" not in _conferir([det], ANTES2)
    texto = _conferir([det], ETAPA2)
    for regra in {"UB118a-20", "UB118a-30", "UB118a-40"}:
        assert (regra in texto) == (regra in regras), regra


def test_etapa_3_i17c_10_e_ub12_05():
    det = _det(indBemMovelUsado="1")
    det["vItem"] = D("100")
    assert "I17c-10" not in _conferir([det], ANTES3, modelo="65")
    assert "I17c-10" in _conferir([det], ETAPA3, modelo="65")
    assert "UB12-05" not in _conferir([det], ANTES3, fin="3")
    assert "UB12-05" in _conferir([det], ETAPA3, fin="3")


@pytest.mark.parametrize(
    ("c_cred", "c_class", "uso", "regra"),
    [
        ("03", "000001", None, "UB122-20"),
        ("01", "410016", None, "UB122-30"),
        ("04", "000001", "2", "UB122-40"),
    ],
)
def test_etapa_3_credito_presumido(c_cred, c_class, uso, regra):
    det = _det(**({"indBemMovelUsado": uso} if uso else {}))
    det["vItem"] = D("100")
    det["imposto"]["IBSCBS"].update(cClassTrib=c_class, gCredPresOper={"cCredPres": c_cred})
    assert regra not in _conferir([det], ANTES3)
    assert regra in _conferir([det], ETAPA3)


def test_etapa_3_credito_presumido_coerente_passa():
    det = _det(indBemMovelUsado="1")
    det["vItem"] = D("100")
    det["imposto"]["IBSCBS"].update(cClassTrib="410016", gCredPresOper={"cCredPres": "03"})
    assert "UB122" not in _conferir([det], ETAPA3)
    det["imposto"]["IBSCBS"].update(cClassTrib="000001", gCredPresOper={"cCredPres": "04"})
    assert "UB122" not in _conferir([det], ETAPA3)


def test_n11_10_origem_obrigatoria_fora_do_mei():
    """N11-10 (966), alterada na v1.61: CRT diferente de 4 exige orig; exceções finNFe 5 e 6."""
    det = {"prod": {}, "imposto": {"ICMS": {"ICMSSN102": {"CSOSN": "102"}}}}
    assert "N11-10" in _conferir([det], date(2026, 12, 14), crt="1")
    assert "N11-10" not in _conferir([det], date(2026, 12, 14), crt="4")
    assert "N11-10" not in _conferir([det], date(2026, 12, 14), crt="1", fin="6")
    det["imposto"]["ICMS"]["ICMSSN102"]["orig"] = "0"
    assert "N11-10" not in _conferir([det], date(2026, 12, 14), crt="1")


def test_etapa_vigente_por_ambiente():
    assert regras_rtc.ETAPA_3.vigente(date(2027, 4, 26), "producao")
    assert not regras_rtc.ETAPA_3.vigente(date(2027, 4, 25), "producao")
    assert regras_rtc.ETAPA_3.vigente(date(2027, 3, 29), "simulacao")
    assert regras_rtc.ETAPA_3.vigente(date(2027, 3, 29), "homologacao")


# ------------------------------------------------------------------ DANFE (NT 2026.010 v1.10)


def _proc(xml: bytes) -> bytes:
    return (
        b'<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00">'
        + xml.split(b"?>", 1)[-1]
        + b"</nfeProc>"
    )


def test_danfe_total_do_ibs_cbs_is_e_total_da_nota_pelo_vnftot():
    """Itens 4.1 (bloco "Total do IBS/CBS/IS") e 4.11 (total exibido = vNFTot quando informado)."""
    from io import BytesIO

    from app.danfe.a4 import extrair_danfe_a4
    from app.danfe.a4_desenho import gerar_danfe_a4
    from pypdf import PdfReader

    corpo = _com_v_item(_ibs())
    corpo["itens"][0]["vItem_cents"] = 10000
    dados = extrair_danfe_a4(_proc(c.gerar(corpo, "55")))
    rotulos = dict(dados.totais_rtc)
    assert rotulos["VALOR DA CBS"] == "0,90" and rotulos["VALOR DO IBS UF"] == "0,10"
    assert (
        rotulos["VALOR DO IBS MUNICÍPIO"] == "0,00" and "VALOR DO IMPOSTO SELETIVO" not in rotulos
    )
    assert dados.valor_total == "100,00"
    pdf = gerar_danfe_a4(dados)
    assert "TOTAL DO IBS/CBS/IS" in "".join(p.extract_text() for p in PdfReader(BytesIO(pdf)).pages)


def test_danfe_sem_reforma_nao_tem_o_bloco_e_usa_o_vnf():
    from app.danfe.a4 import extrair_danfe_a4

    dados = extrair_danfe_a4(_proc(c.gerar(c.venda_interna(), "55")))
    assert dados.totais_rtc == [] and dados.valor_total


def test_danfe_total_exibido_e_o_vnftot_mesmo_diferente_do_vnf():
    from app.danfe.a4 import extrair_danfe_a4

    xml = c.gerar(_com_v_item(_ibs()), "55").replace(
        b"<vNFTot>100.00</vNFTot>", b"<vNFTot>101.00</vNFTot>"
    )
    assert extrair_danfe_a4(_proc(xml)).valor_total == "101,00"


def test_i07_ndpi_na_nfce_e_ndpi_valido_com_ii():
    det = {"prod": {"nDPI": NDPI}, "imposto": {"II": {"vII": D("1")}}}
    assert "I07" not in _conferir([det], ETAPA2)
    assert "I07-10" not in _conferir([det], ANTES2, modelo="65")
    assert "I07-10" in _conferir([det], ETAPA2, modelo="65")


def test_sem_dhemi_a_data_e_a_de_hoje_em_brasilia(monkeypatch):
    """Sem `dhEmi`, a vigência usa o dia corrente em Brasília (o gerador também emite com a hora atual)."""
    from datetime import datetime as dt

    from app.contrato_v2 import pedido

    def relogio(dia: int):
        class Relogio(dt):
            @classmethod
            def now(cls, tz=None):
                return dt(2027, 4, dia, 12, tzinfo=tz)

        return Relogio

    corpo = _ibs("2027-04-25T12:00:00-03:00", "producao")
    del corpo["dhEmi"]
    monkeypatch.setattr(pedido, "datetime", relogio(25))
    _converter(corpo)  # véspera da etapa 3
    monkeypatch.setattr(pedido, "datetime", relogio(26))
    assert "VB01-05" in _regras(_recusa(corpo))


# ------------------------------------------------------------------ contraprova Codex + DeepSeek (2026-12-14)


@pytest.mark.parametrize(
    ("caminho", "existe"),
    [("det/imposto/IBSCBS/cClassTrib", True), ("det/imposto/IBSCBS/gCredPresOper/cCredPres", True),
     ("det/imposto/IBSCBS/gIBSCBS/vBC", True), ("det/imposto/IBSCBS/gIBSCBS/gRedBC", True),
     ("det/imposto/IBSCBS/gIBSCBS/gCBS/indTransicao408", True),
     ("det/imposto/IBSCBS/gIBSCBS/cClassTrib", False), ("det/imposto/IBSCBS/gIBSCBS/gCredPresOper", False)],
)  # fmt: skip
def test_achado_1_posicoes_lidas_pelas_regras_sao_as_do_pl_010i(caminho, existe):
    """`cClassTrib` e `gCredPresOper` são filhos de `IBSCBS` (TTribNFe); `vBC`/`gRedBC`/`gCBS` de `gIBSCBS`."""
    from app.nfe import leiaute

    if existe:
        assert leiaute.elemento(caminho).nome == caminho.rsplit("/", 1)[1]
    else:
        with pytest.raises(KeyError):
            leiaute.elemento(caminho)


@pytest.mark.parametrize(
    ("c_cred", "c_class", "regra"),
    [("03", "000001", "UB122-20"), ("01", "410016", "UB122-30"), ("04", "000001", "UB122-40")],
)
def test_achado_1_ub122_dispara_pelo_pedido_inteiro(c_cred, c_class, regra):
    corpo = _com_v_item(_ibs("2027-04-26T10:00:00-03:00", "producao"))
    ibscbs = corpo["itens"][0]["IBSCBS"]
    ibscbs["cClassTrib"] = c_class
    ibscbs["gCredPresOper"] = {"vBCCredPres_cents": 0, "cCredPres": c_cred}
    assert regra in _regras(_recusa(corpo))
    # Antes da etapa 3 a UB122-20/30/40 não vale; o crédito destes pares já é recusado pela tabela (UB122-12 etc.).
    corpo["dhEmi"] = "2027-04-25T10:00:00-03:00"
    assert regra not in _regras(_recusa(corpo))


def test_achado_2_nota_mista_zera_o_ii_da_nota_inteira():
    """W11-10 (v1.61): "Se houver qualquer item da NF-e com o campo nDPI informado (operações de internação), o
    Total do vII (id:W11) deve ser zero" — a regra é da nota, não do item. W16-10, exceção 4: vII fora do vNF."""
    com = {
        "prod": {"vProd": D("100"), "indTot": "1", "nDPI": NDPI},
        "imposto": {"II": {"vII": D("5")}, "IBSCBS": {}},
    }
    sem = {
        "prod": {"vProd": D("50"), "indTot": "1"},
        "imposto": {"II": {"vII": D("3")}, "IBSCBS": {}},
    }
    icms_tot = totais.calcular([com, sem]).grupo["ICMSTot"]
    assert icms_tot["vII"] == D("0") and icms_tot["vNF"] == D("150")
    icms_tot = totais.calcular([sem]).grupo["ICMSTot"]
    assert icms_tot["vII"] == D("3") and icms_tot["vNF"] == D("53")


def test_achado_2_ndpi_vazio_nao_chega_a_arvore():
    from pydantic import ValidationError

    corpo = _ibs()
    corpo["itens"][0]["nDPI"] = ""
    with pytest.raises(ValidationError):
        PedidoV2In.model_validate(corpo)


def test_achado_2_vitem_zero_ainda_gera_vnftot():
    det = {"prod": {"vProd": D("0"), "indTot": "1"}, "imposto": {"IBSCBS": {}}, "vItem": D("0")}
    assert totais.calcular([det]).grupo["vNFTot"] == D("0")


@pytest.mark.parametrize(
    ("dh", "vigente"),
    [("2027-04-26T02:59:59+00:00", False), ("2027-04-26T03:00:00+00:00", True),
     ("2027-04-25T23:30:00-03:00", False), ("2027-04-25T22:00:00-05:00", True)],
)  # fmt: skip
def test_achado_4_data_de_vigencia_em_brasilia(dh, vigente):
    corpo = _ibs(dh, "producao")
    if vigente:
        assert "VB01-05" in _regras(_recusa(corpo))
    else:
        _converter(corpo)


def test_achado_8_danfe_le_gmono_e_istot_nos_caminhos_do_pl_010i():
    from app.danfe.a4 import TOTAIS_RTC, extrair_danfe_a4
    from app.nfe import leiaute

    for _, tag in TOTAIS_RTC:
        assert leiaute.elemento(f"total/{tag}").nome == tag.rsplit("/", 1)[1]
    assert leiaute.elemento("total/vNFTot").nome == "vNFTot"
    xml = c.gerar(_com_v_item(_ibs()), "55")
    mono = (
        b"<gMono><vIBSMono>1.11</vIBSMono><vCBSMono>2.22</vCBSMono><vIBSMonoReten>3.33</vIBSMonoReten>"
        b"<vCBSMonoReten>4.44</vCBSMonoReten><vIBSMonoRet>0.00</vIBSMonoRet><vCBSMonoRet>0.00</vCBSMonoRet></gMono>"
    )
    xml = xml.replace(b"</IBSCBSTot>", mono + b"</IBSCBSTot>").replace(
        b"<IBSCBSTot>", b"<ISTot><vIS>5.55</vIS></ISTot><IBSCBSTot>"
    )
    rotulos = dict(extrair_danfe_a4(_proc(xml)).totais_rtc)
    assert rotulos["VALOR DO IMPOSTO SELETIVO"] == "5,55"
    assert (
        rotulos["VALOR DO IBS MONOFÁSICO"] == "1,11"
        and rotulos["VALOR DA CBS MONOFÁSICA"] == "2,22"
    )
    assert rotulos["VALOR DO IBS MONOFÁSICO POR RETENÇÃO"] == "3,33"
    assert rotulos["VALOR DA CBS MONOFÁSICA POR RETENÇÃO"] == "4,44"


def test_achado_9_citacao_padronizada_da_nt():
    corpo = _com_v_item(_ibs())
    corpo["itens"][0]["vItem_cents"] = 10001
    corpo["total"]["vNFTot_cents"] = 10001
    regras = [d.get("regra", "") for d in _recusa(corpo).extras["detalhes"]]
    assert any(r.startswith("NT 2025.002-RTC v1.62, VB01-10") for r in regras)
    import inspect

    from app.contrato_v2 import pedido

    assert "NT 2025.002 v1.60" not in inspect.getsource(pedido)
