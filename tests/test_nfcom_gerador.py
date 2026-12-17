"""Gerador da NFCom (`app.nfcom.gerador`): documento com todos os grupos que o motor monta, aceito pelo XSD oficial
carregado pelo teste, chave do MOC §2.1.3 e conversão de unidades. Sem banco e sem rede.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from app.certificates.cofre import CertificadoA1
from app.nfcom import ErroNFCom, gerador, qrcode, xsd
from app.nfcom.pedido import DocumentoNFComIn, EmitenteNFComIn, conferir
from lxml import etree

from notasbr.chave import ChaveAcesso, calcular_dv
from tests import nfcom_comum as c
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.verificacao_xmldsig import certificado_der, erros_xsd, verificar_assinatura

NS = f"{{{c.NS}}}"
MOMENTO = datetime(2026, 12, 13, 10, 0, tzinfo=timezone(timedelta(hours=-3)))


@pytest.fixture(scope="module")
def pfx() -> bytes:
    return gerar_pfx()


@pytest.fixture(scope="module")
def certificado(pfx: bytes) -> CertificadoA1:
    return CertificadoA1.de_pfx(pfx, SENHA.decode())


def _completo() -> tuple[dict, dict]:
    """Pedido com os grupos opcionais: xFant, complemento, fone e e-mail, IE do destinatário, terminal, desconto,
    outras despesas, FUST, FUNTTEL, IBSCBS, segundo item sem CST, fatura completa com PIX e informações adicionais."""
    emitente = c.emitente(xFant="TELECOM")
    emitente["enderEmit"].update(
        {"xCpl": "SALA 2", "fone": "5133334444", "email": "fiscal@telecom.test"}
    )
    documento = c.documento()
    documento["ide"].update({"indPrePago": "1", "indCessaoMeiosRede": "1"})
    documento["dest"].update(
        {"CPF": None, "CNPJ": "11444777000161", "indIEDest": "1", "IE": "0960000001"}
    )
    documento["dest"]["enderDest"]["xMun"] = "PORTO ALEGRE"
    documento["assinante"].update(
        {"dContratoFim": "2027-12-31", "NroTermPrinc": "5133334444", "cUFPrinc": "43"}
    )
    tributado = documento["det"][0]
    tributado["prod"].update({"vDesc_cents": 500, "vOutro_cents": 500})
    tributado["imposto"]["FUST"] = {"vBC_cents": 10000, "pFUST_ppm": 10000, "vFUST_cents": 100}
    tributado["imposto"]["FUNTTEL"] = {
        "vBC_cents": 10000,
        "pFUNTTEL_ppm": 5000,
        "vFUNTTEL_cents": 50,
    }
    tributado["imposto"]["IBSCBS"] = {
        "CST": "000",
        "cClassTrib": "000001",
        "indDoacao": "1",
        "gIBSCBS": {
            "vBC_cents": 10000,
            "gIBSUF": {"pIBSUF_ppm": 1000, "vIBSUF_cents": 10},
            "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
            "vIBS_cents": 10,
            "gCBS": {"pCBS_ppm": 9000, "vCBS_cents": 90},
        },
    }
    tributado["infAdProd"] = "Velocidade contratada 100 Mbps"
    isento = c.item()
    isento["prod"].update(
        {
            "cProd": "SVA",
            "xProd": "SERVICO DE VALOR ADICIONADO",
            "CFOP": None,
            "qFaturada_dec": "2.5",
        }
    )
    isento["prod"].update({"vItem_cents": None, "vItem_dec": "4.12345678", "vProd_cents": 1031})
    isento["imposto"] = {"indSemCST": "1"}
    documento["det"].append(isento)
    documento["total"].update(
        {
            "vProd_cents": 11031,
            "vNF_cents": 11031,
            "vDesc_cents": 500,
            "vOutro_cents": 500,
            "vFUST_cents": 100,
            "vFUNTTEL_cents": 50,
            "IBSCBSTot": {
                "vBCIBSCBS_cents": 10000,
                "gIBS": {
                    "gIBSUF": {"vIBSUF_cents": 10},
                    "gIBSMun": {"vIBSMun_cents": 0},
                    "vIBS_cents": 10,
                },
                "gCBS": {"vCBS_cents": 90},
            },
        }
    )
    documento["gFat"].update(
        {
            "dPerUsoIni": "2026-11-01",
            "dPerUsoFim": "2026-11-30",
            "codDebAuto": "12345",
            "gPIX": {"urlQRCodePIX": "https://pix.example/qr/abc"},
        }
    )
    documento["infAdic"] = {"infAdFisco": "Documento de teste", "infCpl": ["Linha 1", "Linha 2"]}
    return emitente, documento


def _gerar(
    emitente: dict, documento: dict, certificado, *, ambiente: str = "2"
) -> tuple[str, bytes]:
    emit = EmitenteNFComIn.model_validate(emitente)
    doc = DocumentoNFComIn.model_validate(documento)
    totais = conferir(emit, doc, dh_emissao=MOMENTO, ambiente="homologacao")
    identificacao = gerador.Identificacao(
        serie=7, numero=123456789, cnf="7654321", ambiente=ambiente, dh_emissao=MOMENTO
    )
    return gerador.gerar_assinado(emit, doc, identificacao, totais, certificado, cuf="43")


def test_documento_completo_passa_no_xsd_e_a_assinatura_confere(pfx, certificado) -> None:
    emitente, documento = _completo()

    chave, xml = _gerar(emitente, documento, certificado)

    assert erros_xsd(xml, "nfcom-1.00/nfcom_v1.00.xsd") == []
    verificar_assinatura(xml, certificado_der(pfx, SENHA.decode()))
    inf = etree.fromstring(xml).find(f"{NS}infNFCom")
    assert inf.findtext(f"{NS}ide/{NS}indPrePago") == "1"
    assert inf.findtext(f"{NS}emit/{NS}xFant") == "TELECOM"
    assert inf.findtext(f"{NS}dest/{NS}enderDest/{NS}xMun") == "PORTO ALEGRE"
    itens = inf.findall(f"{NS}det")
    assert [i.get("nItem") for i in itens] == ["1", "2"]
    assert itens[1].findtext(f"{NS}prod/{NS}vItem") == "4.12345678"
    assert itens[1].findtext(f"{NS}prod/{NS}qFaturada") == "2.50"
    assert itens[1].find(f"{NS}imposto/{NS}indSemCST") is not None
    assert itens[0].findtext(f"{NS}imposto/{NS}IBSCBS/{NS}gIBSCBS/{NS}gCBS/{NS}pCBS") == "0.90"
    assert inf.findtext(f"{NS}total/{NS}IBSCBSTot/{NS}gIBS/{NS}vIBS") == "0.10"
    assert inf.findtext(f"{NS}total/{NS}vTotDFe") == "110.31"
    assert inf.findtext(f"{NS}gFat/{NS}gPIX/{NS}urlQRCodePIX") == "https://pix.example/qr/abc"
    assert [e.text for e in inf.findall(f"{NS}infAdic/{NS}infCpl")] == ["Linha 1", "Linha 2"]
    assert chave[22:25] == "007" and chave[25:34] == "123456789"


def test_chave_do_moc_cnf_de_sete_e_site_do_autorizador() -> None:
    chave = gerador.montar_chave(
        cuf="43", dh_emissao=MOMENTO, cnpj="11222333000181", serie=1, numero=42, cnf="0001234"
    )

    assert chave[:43] == "4326121122233300018162001000000042100001234"
    assert chave[43] == calcular_dv(chave[:43])
    # A biblioteca comum lê a chave da NFCom com o site do autorizador no começo do "cNF" de 8.
    assert ChaveAcesso.parse(chave).c_nf == "00001234"


@pytest.mark.parametrize(
    ("ppm", "texto"),
    [(180000, "18.00"), (6500, "0.65"), (9000, "0.90"), (1, "0.0001"), (0, "0.00")],
)
def test_percentual_com_duas_ou_quatro_casas(ppm: int, texto: str) -> None:
    assert gerador.percentual(ppm) == texto


@pytest.mark.parametrize(
    ("entrada", "saida"),
    [("1", "1.00"), ("2.5", "2.50"), ("0.12345678", "0.12345678"), ("1E+2", "100.00")],
)
def test_decimal_do_leiaute_com_pelo_menos_duas_casas(entrada: str, saida: str) -> None:
    assert gerador.decimal_leiaute(entrada) == saida


def test_cnf_aleatorio_tem_sete_digitos() -> None:
    assert len(gerador.cnf_aleatorio()) == 7 and gerador.cnf_aleatorio().isdigit()


def test_qrcode_por_autorizador_e_ambiente() -> None:
    assert qrcode.montar(chave="4" * 44, uf="ms", ambiente="1") == (
        f"https://www.dfe.ms.gov.br/nfcom/qrcode?chNFCom={'4' * 44}&tpAmb=1"
    )
    assert qrcode.autorizador("RS") == "SVRS"
    with pytest.raises(qrcode.SemFonteOficial, match="GO"):
        qrcode.montar(chave="4" * 44, uf="GO", ambiente="2")
    with pytest.raises(qrcode.SemFonteOficial, match="MG"):
        qrcode.montar(chave="4" * 44, uf="MG", ambiente="2")


def test_xsd_recusa_com_a_regra_e_a_linha() -> None:
    with pytest.raises(ErroNFCom) as erro:
        xsd.validar(f'<NFCom xmlns="{c.NS}"/>'.encode(), "nfcom_v1.00.xsd")

    assert "nfcom_v1.00.xsd" in str(erro.value) and "linha 1" in str(erro.value)
    assert erro.value.regra.startswith("XSD oficial nfcom_v1.00.xsd")


def test_ambiente_de_producao_declara_1_no_ide_e_no_qrcode(certificado) -> None:
    emitente, documento = c.emitente(), c.documento()

    _, xml = _gerar(emitente, documento, certificado, ambiente="1")

    raiz = etree.fromstring(xml)
    assert raiz.findtext(f"{NS}infNFCom/{NS}ide/{NS}tpAmb") == "1"
    assert raiz.findtext(f"{NS}infNFComSupl/{NS}qrCodNFCom").endswith("&tpAmb=1")
    assert raiz.findtext(f"{NS}infNFCom/{NS}ide/{NS}dhEmi") == "2026-12-13T10:00:00-03:00"


def test_pre_pago_sem_fatura_e_ibscbs_so_com_classificacao(certificado) -> None:
    documento = c.documento()
    documento.pop("gFat")
    documento["ide"]["indPrePago"] = "1"
    documento["det"][0]["imposto"]["IBSCBS"] = {"CST": "410", "cClassTrib": "410001"}

    _, xml = _gerar(c.emitente(), documento, certificado)

    assert erros_xsd(xml, "nfcom-1.00/nfcom_v1.00.xsd") == []
    inf = etree.fromstring(xml).find(f"{NS}infNFCom")
    assert inf.find(f"{NS}gFat") is None
    assert inf.find(f"{NS}det/{NS}imposto/{NS}IBSCBS/{NS}gIBSCBS") is None
    assert inf.find(f"{NS}total/{NS}IBSCBSTot") is None
