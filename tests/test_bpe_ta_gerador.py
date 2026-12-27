"""BP-e TA (`app.bpe.pedido_ta`, `app.bpe.gerador_ta`): regras F12 a F73 e F140 da NT BP-e TA 2025.002 v2.00
conferidas antes de montar, documento aceito pelo `bpeTA_v1.00.xsd`, QR Code com `sign` na contingência. Sem banco e
sem rede."""

from __future__ import annotations

import copy
from datetime import timedelta

import pytest
from app.bpe import gerador, gerador_ta, variante
from app.bpe.pedido import ContingenciaBPeIn
from app.bpe.pedido_ta import DocumentoTAIn, EmitenteTAIn, conferir
from app.certificates.cofre import CertificadoA1
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from lxml import etree
from pydantic import ValidationError

from tests import bpe_comum as c
from tests import bpe_variantes as v
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.verificacao_xmldsig import (
    AssinaturaInvalida,
    adulterar_um_byte,
    certificado_der,
    erros_xsd,
    verificar_assinatura,
)

NS = f"{{{c.NS}}}"
XSD = "bpe-1.00/bpeTA_v1.00.xsd"
CONTINGENCIA = {
    "dhCont": (c.MOMENTO - timedelta(minutes=5)).isoformat(),
    "xJust": "falha de comunicacao com a sefaz",
}


@pytest.fixture(scope="module")
def pfx() -> bytes:
    return gerar_pfx()


@pytest.fixture(scope="module")
def certificado(pfx: bytes) -> CertificadoA1:
    return CertificadoA1.de_pfx(pfx, SENHA.decode())


def _gerar(certificado, emitente=None, documento=None, *, contingencia=None, momento=c.MOMENTO):
    emit = EmitenteTAIn.model_validate(emitente or v.emitente_ta())
    doc = DocumentoTAIn.model_validate(documento or v.documento_ta())
    cont = ContingenciaBPeIn.model_validate(contingencia) if contingencia else None
    totais = conferir(emit, doc, dh_emissao=momento, ambiente="homologacao", contingencia=cont)
    ident = gerador.Identificacao(
        serie=3, numero=77, cbp="12345678", ambiente="2", dh_emissao=momento, contingencia=cont
    )
    return gerador_ta.gerar_assinado(emit, doc, ident, totais, certificado, cuf="43")


def _recusa(documento=None, emitente=None, momento=c.MOMENTO, **kw) -> ErroDeCliente:
    emit = EmitenteTAIn.model_validate(emitente or v.emitente_ta())
    doc = DocumentoTAIn.model_validate(documento or v.documento_ta())
    with pytest.raises(ErroDeCliente) as exc:
        conferir(emit, doc, dh_emissao=momento, ambiente="homologacao", **kw)
    return exc.value


def _regras(erro: ErroDeCliente) -> str:
    return " | ".join(str(d) for d in erro.extras["detalhes"])


def test_ta_valido_no_xsd_com_modal_aereo_vtotdfe_e_qr_code(certificado) -> None:
    chave, xml = _gerar(certificado)
    raiz = etree.fromstring(xml)
    ide = raiz.find(f"{NS}infBPe/{NS}ide")
    assert etree.QName(raiz).localname == "BPeTA" and erros_xsd(xml, XSD) == []
    assert ide.findtext(f"{NS}modal") == "2" and ide.findtext(f"{NS}tpCompra") == "0"
    assert raiz.findtext(f"{NS}infBPe/{NS}imp/{NS}vTotDFe") == "500.00"
    qr = raiz.findtext(f"{NS}infBPeSupl/{NS}qrCodBPe")
    assert qr.startswith("https://dfe-portal.svrs.rs.gov.br/bpe/qrCode?chBPe=" + chave)
    assert "&sign=" not in qr and chave[20:22] == "63"
    assert variante.da_raiz(xml.decode()).slug == "bpe-ta"


def test_ta_contingencia_leva_sign_no_qr_code(certificado) -> None:
    chave, xml = _gerar(certificado, contingencia=CONTINGENCIA)
    raiz = etree.fromstring(xml)
    assert raiz.findtext(f"{NS}infBPe/{NS}ide/{NS}tpEmis") == "2" and chave[34] == "2"
    assert "&sign=" in raiz.findtext(f"{NS}infBPeSupl/{NS}qrCodBPe")


def test_ta_completo_com_comprador_agencia_desconto_e_cartao(certificado) -> None:
    emitente = v.emitente_ta(
        IE="0960012345", xFant="AEREA", ISUFEmit="123456789", tpRegimeIBSCBS="4"
    )
    doc = v.documento_ta()
    doc["ide"]["nroBPIATA"] = "9571234567890"
    doc["comp"] = {"xNome": "COMPRADOR", "CNPJ": "11444777000161", "IE": "ISENTO"}
    doc["agencia"] = {
        "xNome": "AGENCIA",
        "CNPJ": "11444777000161",
        "enderAgencia": {
            "xLgr": "RUA",
            "nro": "1",
            "xBairro": "CENTRO",
            "cMun": c.PORTO_ALEGRE,
            "UF": "RS",
        },
    }
    doc["infPassagem"]["infPassageiro"].update({"CPF": "11144477735", "dNasc": "1990-01-01"})
    doc["infViagem"] = [
        v.viagem_ta(tpTrecho="2"),
        v.viagem_ta(tpTrecho="3", dhConexao=(c.EMBARQUE + timedelta(hours=3)).isoformat()),
    ]
    valor = doc["infValorBPe"]
    valor.update(
        {
            "vBPLiq_cents": 45000,
            "tpDesconto": "10",
            "xDesconto": "MILHAGEM",
            "vDesconto_cents": 1000,
        }
    )
    valor["vPgto_cents"] = 49000
    doc["imp"].update({"vINSSRet_cents": 1, "vTotTrib_cents": 2, "infAdFisco": "fisco"})
    doc["imp"]["vTotDFe_cents"] = 50000
    doc["pag"] = [
        {"tPag": "03", "vPag_cents": 49000, "card": {"tpIntegra": "1", "CNPJ": "11444777000161"}}
    ]
    doc["autXML"] = [{"CPF": "11144477735"}]
    doc["infAdic"] = {"infAdFisco": "f", "infCpl": "c"}
    _, xml = _gerar(certificado, emitente, doc)
    assert erros_xsd(xml, XSD) == []


def test_ta_desde_a_incidencia_soma_ibs_e_cbs_no_vtotdfe(certificado) -> None:
    momento = c.MOMENTO.replace(year=2027, month=3, day=1)
    doc = v.documento_ta()
    doc["infPassagem"]["dhEmb"] = (momento + timedelta(days=1)).isoformat()
    doc["infPassagem"]["dhValidade"] = (momento + timedelta(days=366)).isoformat()
    doc["infViagem"][0]["dhViagem"] = doc["infPassagem"]["dhEmb"]
    # Alíquotas de 2027 sobre R$ 500,00: 0,05 % do estado e do município (R$ 0,25 cada) e CBS de 10,4 % (R$ 52,00).
    doc["imp"]["IBSCBS"]["gIBSCBS"] |= {
        "gIBSUF": {"pIBSUF_ppm": 500, "vIBSUF_cents": 25},
        "gIBSMun": {"pIBSMun_ppm": 500, "vIBSMun_cents": 25},
        "gCBS": {"pCBS_ppm": 104000, "vCBS_cents": 5200},
    }
    doc["imp"]["vTotDFe_cents"] = 55250
    _, xml = _gerar(certificado, documento=doc, momento=momento)
    assert etree.fromstring(xml).findtext(f"{NS}infBPe/{NS}imp/{NS}vTotDFe") == "552.50"
    doc["imp"]["vTotDFe_cents"] = 50000
    assert CodigoErro.TOTAL_DIVERGENTE is _recusa(doc, momento=momento).codigo


def test_ta_capacidades_fora_do_lote_sao_409() -> None:
    doc = v.documento_ta()
    doc["ide"].update({"tpBPe": "3", "tpCompra": "2"})
    erro = _recusa(doc)
    assert erro.codigo is CodigoErro.CAPACIDADE_INDISPONIVEL
    assert {d["campo"] for d in erro.extras["detalhes"]} == {"ide.tpBPe", "ide.tpCompra"}


def test_ta_emitente_e_municipios_f24_f32_f33_f12_f14_f15_f16_f17() -> None:
    assert "F24" in _regras(_recusa(emitente=v.emitente_ta(CNPJ="11111111111111")))
    emit = v.emitente_ta()
    emit["enderEmit"]["cMun"] = "4314999"
    assert "F33" in _regras(_recusa(emitente=emit))
    emit["enderEmit"]["cMun"] = c.FLORIANOPOLIS
    assert "F32" in _regras(_recusa(emitente=emit))
    doc = v.documento_ta()
    doc["ide"]["cMunIni"] = c.FLORIANOPOLIS
    assert "F12" in _regras(_recusa(doc))
    doc["ide"]["cMunIni"] = "4314999"
    assert "F14" in _regras(_recusa(doc))
    doc = v.documento_ta()
    doc["ide"]["cMunFim"] = c.PORTO_ALEGRE
    assert "F15" in _regras(_recusa(doc))
    doc["ide"]["cMunFim"] = "4205999"
    assert "F16" in _regras(_recusa(doc))
    doc["ide"].update({"UFFim": "EX", "cMunFim": c.FLORIANOPOLIS})
    assert "F17" in _regras(_recusa(doc))


def test_ta_f13_nao_e_aplicada_uf_de_inicio_diferente_do_emitente() -> None:
    doc = v.documento_ta()
    doc["ide"].update({"UFIni": "SC", "cMunIni": c.FLORIANOPOLIS})
    conferir(
        EmitenteTAIn.model_validate(v.emitente_ta()),
        DocumentoTAIn.model_validate(doc),
        dh_emissao=c.MOMENTO,
        ambiente="homologacao",
    )


def test_ta_comprador_agencia_e_passageiro_f18_f34_a_f46() -> None:
    doc = v.documento_ta()
    doc["comp"] = {
        "xNome": "COMPRADOR",
        "CNPJ": "11111111111111",
        "enderComp": {"xLgr": "R", "nro": "1", "xBairro": "B", "cMun": "9999998", "UF": "EX"},
    }
    texto = _regras(_recusa(doc))
    assert "F34" in texto and "F38" in texto
    doc["comp"] = {
        "xNome": "COMPRADOR",
        "CPF": "11111111111",
        "enderComp": {"xLgr": "R", "nro": "1", "xBairro": "B", "cMun": c.FLORIANOPOLIS, "UF": "RS"},
    }
    texto = _regras(_recusa(doc))
    assert "F35" in texto and "F36" in texto
    doc["comp"]["enderComp"]["cMun"] = "4314999"
    assert "F37" in _regras(_recusa(doc))
    doc = v.documento_ta()
    doc["agencia"] = {
        "xNome": "AGENCIA",
        "CNPJ": "11111111111111",
        "enderAgencia": {
            "xLgr": "R",
            "nro": "1",
            "xBairro": "B",
            "cMun": c.FLORIANOPOLIS,
            "UF": "RS",
        },
    }
    texto = _regras(_recusa(doc))
    assert "F43" in texto and "F44" in texto
    doc["agencia"]["enderAgencia"]["cMun"] = "4314999"
    assert "F45" in _regras(_recusa(doc))
    doc["agencia"]["enderAgencia"].update({"UF": "EX", "cMun": c.FLORIANOPOLIS})
    assert "F46" in _regras(_recusa(doc))
    doc = v.documento_ta()
    doc["infPassagem"]["infPassageiro"]["CPF"] = "11111111111"
    assert "F18" in _regras(_recusa(doc))


def test_ta_tipo_de_compra_f50_f51_f52() -> None:
    doc = v.documento_ta()
    doc["infPassagem"].pop("infPassageiro")
    assert "F50" in _regras(_recusa(doc))
    doc = v.documento_ta()
    doc["ide"]["tpCompra"] = "1"
    texto = _regras(_recusa(doc))
    assert "F51" in texto and "F52" in texto
    doc["infPassagem"].pop("infPassageiro")
    doc["comp"] = {"xNome": "FRETADOR", "CNPJ": "11444777000161"}
    conferir(
        EmitenteTAIn.model_validate(v.emitente_ta()),
        DocumentoTAIn.model_validate(doc),
        dh_emissao=c.MOMENTO,
        ambiente="homologacao",
    )


def test_ta_trechos_f19_a_f23_e_embarque_f49() -> None:
    doc = v.documento_ta()
    doc["infViagem"][0]["tpTrecho"] = "2"
    assert "F19" in _regras(_recusa(doc))
    doc["infViagem"] = [v.viagem_ta(tpTrecho="1"), v.viagem_ta(tpTrecho="3")]
    texto = _regras(_recusa(doc))
    assert "F20" in texto and "F21" in texto
    doc["infViagem"] = [
        v.viagem_ta(tpTrecho="2", dhConexao=c.EMBARQUE.isoformat()),
        v.viagem_ta(tpTrecho="3", dhConexao=c.EMBARQUE.isoformat()),
    ]
    texto = _regras(_recusa(doc))
    assert "F22" in texto and "F23" in texto
    doc = v.documento_ta()
    doc["infPassagem"]["dhEmb"] = (c.MOMENTO - timedelta(hours=1)).isoformat()
    assert "F49" in _regras(_recusa(doc))


def test_ta_valores_f63_a_f73() -> None:
    doc = v.documento_ta()
    valor = doc["infValorBPe"]
    valor["vBP_cents"] = 1_000_000_000
    assert "F63" in _regras(_recusa(doc))
    doc = v.documento_ta()
    doc["infValorBPe"]["Comp"][0]["vComp_cents"] = 1
    assert "F64" in str(_recusa(doc).extras["detalhes"])
    doc = v.documento_ta()
    doc["infValorBPe"]["tpDesconto"] = "03"
    texto = _regras(_recusa(doc))
    assert "F65" in texto and "F66" in texto
    doc = v.documento_ta()
    doc["infValorBPe"]["xDesconto"] = "algo"
    assert "F67" in _regras(_recusa(doc))
    doc = v.documento_ta()
    doc["infValorBPe"].update(
        {"vBP_cents": 0, "vPgto_cents": 0, "Comp": [{"tpComp": "01", "vComp_cents": 0}]}
    )
    doc["pag"][0]["vPag_cents"] = 0
    assert "F68" in _regras(_recusa(doc))
    doc = v.documento_ta()
    doc["infValorBPe"]["vPgto_cents"] = 49999
    assert "F70" in str(_recusa(doc).extras["detalhes"])
    doc = v.documento_ta()
    doc["pag"] = [
        {"tPag": "04", "vPag_cents": 40000, "card": {"tpIntegra": "1", "CNPJ": "11111111111111"}}
    ]
    assert "F73" in _regras(_recusa(doc))
    doc["pag"] = [{"tPag": "01", "vPag_cents": 40000}]
    assert "F69" in _regras(_recusa(doc))
    doc["pag"] = [{"tPag": "03", "vPag_cents": 50000}]
    assert "F71" in _regras(_recusa(doc))


def test_ta_ibscbs_aritmetica_soma_e_vtotdfe() -> None:
    doc = v.documento_ta()
    grupo = doc["imp"]["IBSCBS"]["gIBSCBS"]
    grupo["gIBSUF"]["vIBSUF_cents"] = 51
    grupo["gIBSMun"]["vIBSMun_cents"] = 1
    grupo["gCBS"]["vCBS_cents"] = 451
    grupo["vIBS_cents"] = 99
    doc["imp"]["vTotDFe_cents"] = 1
    erro = _recusa(doc)
    assert {d["grupo"] for d in erro.extras["detalhes"]} == {
        "gIBSUF",
        "gIBSMun",
        "gCBS",
        "gIBSCBS.vIBS",
    }
    assert erro.codigo is CodigoErro.TRIBUTO_INCONSISTENTE


def test_ta_sem_grupo_gibscbs_vtotdfe_e_o_bilhete(certificado) -> None:
    doc = v.documento_ta()
    doc["imp"]["IBSCBS"] = {"CST": "410", "cClassTrib": "410999"}
    _, xml = _gerar(certificado, documento=doc)
    assert erros_xsd(xml, XSD) == []


def test_ta_autxml_e_contingencia_f07() -> None:
    doc = v.documento_ta()
    doc["autXML"] = [{"CNPJ": "11111111111111"}, {"CPF": "11111111111"}, {"CNPJ": "11111111111111"}]
    texto = _regras(_recusa(doc))
    assert "466" in texto and "467" in texto and "412" in texto
    cont = ContingenciaBPeIn.model_validate(
        {
            "dhCont": (c.MOMENTO + timedelta(minutes=5)).isoformat(),
            "xJust": "falha de comunicacao com a sefaz",
        }
    )
    assert "F07" in _regras(_recusa(contingencia=cont))


def test_ta_formato_recusado_na_entrada() -> None:
    base = v.documento_ta()
    casos = []
    for caminho in (("ide", "tpCompra", "3"), ("infViagem", 0, "tpServ", "1")):
        doc = copy.deepcopy(base)
        alvo = doc
        for chave in caminho[:-2]:
            alvo = alvo[chave]
        alvo[caminho[-2]] = caminho[-1]
        casos.append(doc)
    sem_imposto = copy.deepcopy(base)
    sem_imposto["imp"] = {}
    casos.append(sem_imposto)
    duas_identidades = copy.deepcopy(base)
    duas_identidades["comp"] = {"xNome": "AB", "CNPJ": "11444777000161", "CPF": "11144477735"}
    casos.append(duas_identidades)
    for doc in casos:
        with pytest.raises(ValidationError):
            DocumentoTAIn.model_validate(doc)


def test_ta_assinatura_confere_e_um_byte_adulterado_invalida(certificado, pfx) -> None:
    _, xml = _gerar(certificado)
    der = certificado_der(pfx, SENHA.decode())

    assert verificar_assinatura(xml, der).tag == f"{NS}infBPe"
    with pytest.raises(AssinaturaInvalida):
        verificar_assinatura(adulterar_um_byte(xml, b"<xNome>"), der)


def test_ta_sign_do_qr_code_da_contingencia_confere_com_a_chave_publica(certificado, pfx) -> None:
    import base64

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.x509 import load_der_x509_certificate

    chave, xml = _gerar(certificado, contingencia=CONTINGENCIA)
    qr = etree.fromstring(xml).findtext(f"{NS}infBPeSupl/{NS}qrCodBPe")
    assinatura = base64.b64decode(qr.split("&sign=", 1)[1])
    publica = load_der_x509_certificate(certificado_der(pfx, SENHA.decode())).public_key()
    publica.verify(assinatura, chave.encode(), padding.PKCS1v15(), hashes.SHA1())


def test_ta_multiplo_sem_passageiro_e_comprador_sem_endereco_valida_no_xsd(certificado) -> None:
    """tpCompra 1 (fretamento): comprador obrigatório, sem passageiro (F51 e F52); o endereço do comprador do TA é
    opcional (NT BP-e 2026.004 v1.02 §5)."""
    doc = v.documento_ta()
    doc["ide"]["tpCompra"] = "1"
    doc["infPassagem"].pop("infPassageiro")
    doc["comp"] = {"xNome": "FRETADOR", "CNPJ": "11444777000161"}
    _, xml = _gerar(certificado, documento=doc)
    raiz = etree.fromstring(xml)
    assert erros_xsd(xml, XSD) == []
    assert raiz.find(f"{NS}infBPe/{NS}comp/{NS}enderComp") is None
    assert raiz.find(f"{NS}infBPe/{NS}infPassagem/{NS}infPassageiro") is None


def test_ta_comprador_com_endereco_leva_o_endereco_do_ibge(certificado) -> None:
    doc = v.documento_ta()
    doc["comp"] = {
        "xNome": "COMPRADOR",
        "CPF": "11144477735",
        "enderComp": {
            "xLgr": "RUA",
            "nro": "1",
            "xBairro": "CENTRO",
            "cMun": c.PORTO_ALEGRE,
            "UF": "RS",
        },
    }
    _, xml = _gerar(certificado, documento=doc)
    ender = etree.fromstring(xml).find(f"{NS}infBPe/{NS}comp/{NS}enderComp")
    assert ender.findtext(f"{NS}xMun") == "Porto Alegre" and erros_xsd(xml, XSD) == []


def test_ta_limite_do_vbp_e_o_da_regra_f63_e_nao_o_do_bpe_normal() -> None:
    """F63: o TA vai até R$ 9.999.999,99 (o BP-e normal, R$ 999.999,99)."""
    doc = v.documento_ta()
    centavos = 500_000_000
    doc["infValorBPe"].update(
        {
            "vBP_cents": centavos,
            "vPgto_cents": centavos,
            "Comp": [{"tpComp": "01", "vComp_cents": centavos}],
        }
    )
    doc["pag"][0]["vPag_cents"] = centavos
    doc["imp"]["IBSCBS"] = {"CST": "410", "cClassTrib": "410999"}
    conferir(
        EmitenteTAIn.model_validate(v.emitente_ta()),
        DocumentoTAIn.model_validate(doc),
        dh_emissao=c.MOMENTO,
        ambiente="homologacao",
    )
    doc["infValorBPe"].update({"vBP_cents": 1_000_000_000})
    assert "F63" in _regras(_recusa(doc))
