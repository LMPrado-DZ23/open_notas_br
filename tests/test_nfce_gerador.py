"""Geração local mínima da NFC-e, sem transmissão."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from app.core.schemas import raiz_schemas
from app.nfe.assinatura import assinar_nfe
from app.nfe.base import Destinatario, Emitente, ErroDeNFe, Item, NotaFiscal
from app.nfe.gerador import gerar_nfe
from lxml import etree

from tests.test_fase2_certificado import SENHA, gerar_pfx


def _nota(**extra) -> NotaFiscal:
    dados = {
        "numero": 12,
        "serie": 1,
        "emitente": Emitente(
            cnpj="11222333000181",
            nome="EMITENTE TESTE",
            ie="1234567890",
            crt="1",
            logradouro="RUA A",
            numero="1",
            bairro="CENTRO",
            municipio="AGUAS LINDAS DE GOIAS",
            codigo_municipio="5200258",
            uf="GO",
            cep="72910000",
        ),
        "destinatario": Destinatario(
            documento="11144477735",
            nome="CONSUMIDOR TESTE",
            logradouro="RUA B",
            numero="2",
            bairro="CENTRO",
            municipio="GOIANIA",
            codigo_municipio="5208707",
            uf="GO",
            cep="74000000",
        ),
        "itens": [
            Item(
                codigo="1",
                descricao="PRODUTO TESTE",
                ncm="12345678",
                cfop="5102",
                unidade="UN",
                quantidade=Decimal("1"),
                valor_unitario=Decimal("10.00"),
                valor_total=Decimal("10.00"),
                cst="00",
                icms_situacao="102",
            )
        ],
        "modelo": "65",
        "url_qrcode": "https://nfce.exemplo.gov.br/nfce/qrcode",
        "url_consulta": "https://nfce.exemplo.gov.br/nfce/consulta",
        "ambiente": "2",
    }
    dados.update(extra)
    return NotaFiscal(**dados)


@pytest.fixture(scope="module")
def certificado_local():
    from app.certificates.cofre import CertificadoA1

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def test_gerador_nfce_monta_modelo_chave_e_qrcode() -> None:
    xml = gerar_nfe(_nota())
    raiz = etree.fromstring(xml)
    inf = raiz.find("{*}infNFe")
    assert inf is not None
    assert inf.findtext("{*}ide/{*}mod") == "65"
    assert inf.get("Id", "").startswith("NFe")
    assert inf.get("Id", "")[3 + 20 : 3 + 22] == "65"
    qr = raiz.findtext("{*}infNFeSupl/{*}qrCode")
    assert qr is not None and qr.endswith("|3|2")
    assert raiz.findtext("{*}infNFeSupl/{*}urlChave") == "https://nfce.exemplo.gov.br/nfce/consulta"
    assert inf.findtext("{*}ide/{*}tpImp") == "4"


def test_nfce_sem_url_publica_recusa_antes_de_gerar() -> None:
    nota = _nota(url_qrcode=None)
    with pytest.raises(ErroDeNFe, match="URL pública"):
        nota.validar()


def test_nfce_sem_url_de_consulta_por_chave_recusa() -> None:
    nota = _nota(url_consulta=None)
    with pytest.raises(ErroDeNFe, match="consulta pela chave"):
        nota.validar()


def test_gerador_nfce_offline_monta_tpemis_chave_e_qrcode_assinado() -> None:
    # O dia faz parte do payload offline v3; fixe-o para o teste não mudar à
    # meia-noite e tornar a suíte intermitente.
    xml = gerar_nfe(
        _nota(
            tipo_emissao="9",
            assinatura_qrcode="assinatura-local-de-teste",
            dh_emissao=datetime(2026, 12, 4, 12, 0, 0),
            dh_contingencia=datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
            justificativa_contingencia="SEFAZ sem resposta no PDV",
        )
    )
    raiz = etree.fromstring(xml)
    inf = raiz.find("{*}infNFe")
    assert inf is not None
    assert inf.findtext("{*}ide/{*}tpEmis") == "9"
    assert inf.get("Id", "")[3 + 20 : 3 + 22] == "65"
    assert raiz.findtext("{*}infNFeSupl/{*}qrCode").endswith(
        "|3|2|04|10.00|1|11144477735|assinatura-local-de-teste"
    )


def test_nfce_offline_sem_assinatura_recusa_antes_de_gerar() -> None:
    with pytest.raises(ErroDeNFe, match="assinatura"):
        _nota(
            tipo_emissao="9",
            dh_contingencia=datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
            justificativa_contingencia="SEFAZ sem resposta no PDV",
        ).validar()


def test_nfce_modelo_invalido_recusa() -> None:
    with pytest.raises(ErroDeNFe, match="modelo"):
        _nota(modelo="99").validar()


def test_nfce_offline_com_tp_emis_invalido_recusa() -> None:
    with pytest.raises(ErroDeNFe, match="tpEmis"):
        _nota(tipo_emissao="4").validar()


def test_nfce_online_com_assinatura_qrcode_recusa() -> None:
    with pytest.raises(ErroDeNFe, match="só pode"):
        _nota(assinatura_qrcode="assinatura-local-de-teste").validar()


def test_nfce_assinada_valida_no_xsd_oficial(certificado_local) -> None:
    assinada = assinar_nfe(gerar_nfe(_nota()), certificado_local)
    schema = etree.XMLSchema(etree.parse(str(raiz_schemas() / "nfe-4.00" / "nfe_v4.00.xsd")))
    assert schema.validate(etree.fromstring(assinada)), str(schema.error_log)
