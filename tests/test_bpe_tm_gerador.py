"""BP-e TM (`app.bpe.pedido_tm`, `app.bpe.gerador_tm`): regras H12 a H43 da NT BP-e 2020.002 v1.01 conferidas antes de
montar, documento aceito pelo `bpeTM_v1.00.xsd`, chave do MOC §2.1 com `tpBPe` 4 e assinatura. Sem banco e sem rede."""

from __future__ import annotations

import copy
from datetime import timedelta

import pytest
from app.bpe import gerador, gerador_tm, variante, xsd
from app.bpe.pedido import ContingenciaBPeIn, EmitenteBPeIn
from app.bpe.pedido_tm import DocumentoTMIn, conferir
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


@pytest.fixture(scope="module")
def pfx() -> bytes:
    return gerar_pfx()


@pytest.fixture(scope="module")
def certificado(pfx: bytes) -> CertificadoA1:
    return CertificadoA1.de_pfx(pfx, SENHA.decode())


def _gerar(certificado, emitente=None, documento=None, *, contingencia=None):
    emit = EmitenteBPeIn.model_validate(emitente or v.emitente_tm())
    doc = DocumentoTMIn.model_validate(documento or v.documento_tm())
    cont = ContingenciaBPeIn.model_validate(contingencia) if contingencia else None
    totais = conferir(emit, doc, dh_emissao=c.MOMENTO, ambiente="homologacao", contingencia=cont)
    ident = gerador.Identificacao(
        serie=3, numero=77, cbp="12345678", ambiente="2", dh_emissao=c.MOMENTO, contingencia=cont
    )
    return gerador_tm.gerar_assinado(emit, doc, ident, totais, certificado, cuf="43")


def _recusa(documento=None, emitente=None, **kw) -> ErroDeCliente:
    emit = EmitenteBPeIn.model_validate(emitente or v.emitente_tm())
    doc = DocumentoTMIn.model_validate(documento or v.documento_tm())
    with pytest.raises(ErroDeCliente) as exc:
        conferir(emit, doc, dh_emissao=c.MOMENTO, ambiente="homologacao", **kw)
    return exc.value


def _regras(erro: ErroDeCliente) -> str:
    return " | ".join(str(d.get("regra", "")) for d in erro.extras["detalhes"])


def test_tm_valido_no_xsd_com_tp_bpe_4_e_sem_qr_code(certificado) -> None:
    chave, xml = _gerar(certificado)
    raiz = etree.fromstring(xml)
    assert (
        etree.QName(raiz).localname == "BPeTM" and erros_xsd(xml, "bpe-1.00/bpeTM_v1.00.xsd") == []
    )
    assert raiz.findtext(f"{NS}infBPe/{NS}ide/{NS}tpBPe") == "4"
    assert raiz.find(f"{NS}infBPeSupl") is None
    assert chave[20:22] == "63" and chave[34] == "1"
    assert variante.da_raiz(xml.decode()).slug == "bpe-tm"


def test_tm_contingencia_leva_dhcont_e_xjust_sem_sign(certificado) -> None:
    cont = {
        "dhCont": (c.MOMENTO - timedelta(minutes=5)).isoformat(),
        "xJust": "falha de comunicacao com a sefaz",
    }
    chave, xml = _gerar(certificado, contingencia=cont)
    ide = etree.fromstring(xml).find(f"{NS}infBPe/{NS}ide")
    assert ide.findtext(f"{NS}tpEmis") == "2" and chave[34] == "2"
    assert ide.findtext(f"{NS}dhCont") and ide.findtext(f"{NS}xJust")
    assert b"sign=" not in xml


def test_tm_com_todos_os_opcionais_valida_no_xsd(certificado) -> None:
    doc = v.documento_tm()
    trecho = doc["detBPeTM"][0]["det"][0]
    trecho["vBPLiq_cents"] = 14000
    trecho["imp"]["infAdFisco"] = "norma"
    doc["total"].update({"vBPLiq_cents": 14000, "vTotDFe_cents": 15000})
    doc["autXML"] = [{"CNPJ": "11444777000161"}]
    doc["infAdic"] = {"infAdFisco": "fisco", "infCpl": "contribuinte"}
    doc["detBPeTM"].append(
        {
            "idEqpCont": "2",
            "UFIniViagem": "RS",
            "det": [
                v.trecho_tm(
                    nViagem="2",
                    cMunFim=None,
                    nContInicio=None,
                    nContFim=None,
                    imp={"ICMSSN": {"CST": "90", "indSN": "1"}},
                    vBP_cents=0,
                    qPass="0",
                    Comp=[{"xNome": "ISENTOS", "qComp": "00000"}],
                )
            ],
        }
    )
    doc["total"].update({"qPass": "50"})
    doc["detBPeTM"][1]["det"][0].pop("cMunFim")
    for chave in ("nContInicio", "nContFim"):
        doc["detBPeTM"][1]["det"][0].pop(chave)
    doc["detBPeTM"][1]["det"][0]["vBPLiq_cents"] = 0
    _, xml = _gerar(certificado, documento=doc)
    assert erros_xsd(xml, "bpe-1.00/bpeTM_v1.00.xsd") == []


def test_tm_rodoviario_exige_tar_h26() -> None:
    erro = _recusa(emitente=v.emitente_tm(TAR=None))
    assert "H26" in _regras(erro)
    emit = v.emitente_tm(TAR=None)
    doc = v.documento_tm()
    doc["ide"]["modal"] = "3"
    EmitenteBPeIn.model_validate(emit)
    conferir(
        EmitenteBPeIn.model_validate(emit),
        DocumentoTMIn.model_validate(doc),
        dh_emissao=c.MOMENTO,
        ambiente="homologacao",
    )


def test_tm_cnpj_e_municipio_do_emitente_h17_h24_h25() -> None:
    assert "H17" in _regras(_recusa(emitente=v.emitente_tm(CNPJ="11111111111111")))
    emit = v.emitente_tm()
    emit["enderEmit"]["cMun"] = "4314999"
    assert "H25" in _regras(_recusa(emitente=emit))
    emit["enderEmit"]["cMun"] = c.FLORIANOPOLIS
    assert "H24" in _regras(_recusa(emitente=emit))


def test_tm_municipios_do_trecho_h12_h13_h14_h15() -> None:
    doc = v.documento_tm()
    viagem = doc["detBPeTM"][0]
    viagem["det"][0]["cMunIni"] = c.FLORIANOPOLIS
    assert "H12" in _regras(_recusa(doc))
    viagem["det"][0]["cMunIni"] = "4314999"
    assert "H14" in _regras(_recusa(doc))
    doc = v.documento_tm()
    doc["detBPeTM"][0]["det"][0]["cMunFim"] = c.FLORIANOPOLIS
    assert "H13" in _regras(_recusa(doc))
    doc["detBPeTM"][0]["det"][0]["cMunFim"] = "4314999"
    assert "H15" in _regras(_recusa(doc))


def test_tm_sem_uf_fim_o_municipio_de_fim_so_precisa_existir() -> None:
    doc = v.documento_tm()
    doc["detBPeTM"][0].pop("UFFimViagem")
    doc["detBPeTM"][0]["det"][0]["cMunFim"] = c.FLORIANOPOLIS
    conferir(
        EmitenteBPeIn.model_validate(v.emitente_tm()),
        DocumentoTMIn.model_validate(doc),
        dh_emissao=c.MOMENTO,
        ambiente="homologacao",
    )


def test_tm_contadores_h16_e_icms_h30_h32() -> None:
    doc = v.documento_tm()
    doc["detBPeTM"][0]["det"][0]["nContFim"] = "100"
    assert "H16" in _regras(_recusa(doc))
    doc = v.documento_tm()
    doc["detBPeTM"][0]["det"][0]["imp"]["ICMS00"]["vICMS_cents"] = 1801
    erro = _recusa(doc)
    assert erro.codigo is CodigoErro.TRIBUTO_INCONSISTENTE and "H30" in _regras(erro)
    doc = v.documento_tm()
    doc["detBPeTM"][0]["det"][0]["imp"]["ICMS00"].update(
        {"vBC_cents": 20000, "pICMS_ppm": 1000000, "vICMS_cents": 20000}
    )
    assert "H32" in _regras(_recusa(doc))


def test_tm_componentes_h31_e_totais_h33_a_h36_e_limite_h29() -> None:
    doc = v.documento_tm()
    doc["detBPeTM"][0]["det"][0]["Comp"][0]["qComp"] = "00031"
    erro = _recusa(doc)
    assert erro.codigo is CodigoErro.TOTAL_DIVERGENTE and "H31" in str(erro.extras["detalhes"])
    doc = v.documento_tm()
    doc["total"].update({"qPass": "51", "vBP_cents": 15001, "vBC_cents": 1, "vICMS_cents": 2})
    texto = str(_recusa(doc).extras["detalhes"])
    for regra in ("H33", "H34", "H35", "H36"):
        assert regra in texto
    doc = v.documento_tm()
    trecho = doc["detBPeTM"][0]["det"][0]
    trecho["vBP_cents"] = doc["total"]["vBP_cents"] = 100_000_000
    trecho["imp"] = {"ICMS45": {"CST": "40"}}
    doc["total"].update({"vBC_cents": 0, "vICMS_cents": 0})
    assert "H29" in _regras(_recusa(doc))


def test_tm_liquido_e_vtotdfe_conferidos() -> None:
    doc = v.documento_tm()
    doc["detBPeTM"][0]["det"][0]["vBPLiq_cents"] = 14000
    doc["total"]["vBPLiq_cents"] = 13000
    assert "1054" in str(_recusa(doc).extras["detalhes"])
    doc = v.documento_tm()
    doc["total"]["vTotDFe_cents"] = 1
    assert "365" in str(_recusa(doc).extras["detalhes"])


def test_tm_autxml_h41_h42_h43_e_contingencia_h07() -> None:
    doc = v.documento_tm()
    doc["autXML"] = [{"CNPJ": "11111111111111"}, {"CPF": "11111111111"}, {"CNPJ": "11111111111111"}]
    texto = _regras(_recusa(doc))
    assert "H41" in texto and "H42" in texto and "H43" in texto
    cont = ContingenciaBPeIn.model_validate(
        {
            "dhCont": (c.MOMENTO + timedelta(minutes=5)).isoformat(),
            "xJust": "falha de comunicacao com a sefaz",
        }
    )
    assert "H07" in _regras(_recusa(contingencia=cont))


def test_tm_formato_do_pedido_recusado_na_entrada() -> None:
    base = v.documento_tm()
    casos = []
    for caminho, valor in (
        (("ide", "CFOP"), "0000"),
        (("ide", "modal"), "2"),
    ):
        doc = copy.deepcopy(base)
        doc[caminho[0]][caminho[1]] = valor
        casos.append(doc)
    repetido = copy.deepcopy(base)
    repetido["detBPeTM"].append(copy.deepcopy(repetido["detBPeTM"][0]))
    casos.append(repetido)
    contador = copy.deepcopy(base)
    del contador["detBPeTM"][0]["det"][0]["nContFim"]
    casos.append(contador)
    sem_icms = copy.deepcopy(base)
    sem_icms["detBPeTM"][0]["det"][0]["imp"] = {}
    casos.append(sem_icms)
    for doc in casos:
        with pytest.raises(ValidationError):
            DocumentoTMIn.model_validate(doc)


def test_tm_xsd_recusa_raiz_de_outro_documento(certificado) -> None:
    _, xml = _gerar(certificado)
    with pytest.raises(Exception, match=r"bpe_v1\.00\.xsd"):
        xsd.validar(xml, "bpe_v1.00.xsd")


def test_tm_assinatura_confere_e_um_byte_adulterado_invalida(certificado, pfx) -> None:
    _, xml = _gerar(certificado)
    der = certificado_der(pfx, SENHA.decode())

    assert verificar_assinatura(xml, der).tag == f"{NS}infBPe"
    with pytest.raises(AssinaturaInvalida):
        verificar_assinatura(adulterar_um_byte(xml, b"<xNome>"), der)


@pytest.mark.parametrize("xml", [None, "", "<BPeTM", "<qualquer xmlns='x'/>"])
def test_variante_sem_xml_legivel_ou_de_raiz_desconhecida_e_o_bpe_normal(xml) -> None:
    """Documentos gravados antes das variantes (e dado ilegível) seguem como BP-e normal."""
    assert variante.da_raiz(xml) is variante.COMUM


def test_variante_pela_raiz_e_pelo_slug() -> None:
    assert variante.da_raiz("<BPeTM xmlns='x'/>") is variante.TM
    assert variante.da_raiz("<BPeTA xmlns='x'/>") is variante.TA
    assert variante.POR_SLUG["bpe-tm"] is variante.TM
