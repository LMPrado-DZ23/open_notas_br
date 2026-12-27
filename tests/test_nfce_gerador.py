"""Geração local mínima da NFC-e, sem transmissão."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from app.core.schemas import raiz_schemas
from app.nfe.assinatura import assinar_nfe
from app.nfe.base import Destinatario, Emitente, ErroDeNFe, Item, NotaFiscal
from app.nfe.gerador import gerar_nfe
from lxml import etree

from tests.nfe_comum import ITEM_DOMINIO, NOTA_DOMINIO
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
            ind_ie_dest="9",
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
                **ITEM_DOMINIO,
                descricao="PRODUTO TESTE",
                ncm="12345678",
                cfop="5102",
                unidade="UN",
                quantidade=Decimal("1"),
                valor_unitario=Decimal("10.00"),
                valor_total=Decimal("10.00"),
                cst="102",
            )
        ],
        "modelo": "65",
        **NOTA_DOMINIO,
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


@pytest.mark.parametrize("tipo_emissao", ["6", "7"])
def test_nfce_nao_tem_svc(tipo_emissao: str) -> None:
    nota = _nota(tipo_emissao=tipo_emissao)
    with pytest.raises(ErroDeNFe, match="NFC-e aceita tpEmis"):
        nota.validar()


def test_gerador_nfce_offline_monta_tpemis_chave_e_qrcode_assinado() -> None:
    # O dia faz parte do payload offline v3; fixe-o para o teste não mudar à
    # meia-noite e tornar a suíte intermitente.
    conteudos: list[str] = []

    def assinar(conteudo: str) -> str:
        conteudos.append(conteudo)
        return "assinatura-local-de-teste"

    xml = gerar_nfe(
        _nota(
            tipo_emissao="9",
            dh_emissao=datetime(2026, 12, 4, 12, 0, 0),
            dh_contingencia=datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
            justificativa_contingencia="SEFAZ sem resposta no PDV",
        ),
        assinar_qrcode=assinar,
    )
    raiz = etree.fromstring(xml)
    inf = raiz.find("{*}infNFe")
    assert inf is not None
    assert inf.findtext("{*}ide/{*}tpEmis") == "9"
    assert inf.get("Id", "")[3 + 20 : 3 + 22] == "65"
    # 6º parâmetro: 2 = CPF (DANFE NFC-e v6.0 §4.4.2, Tabela 7: "1=CNPJ; 2=CPF").
    assert raiz.findtext("{*}infNFeSupl/{*}qrCode").endswith(
        "|3|2|04|10.00|2|11144477735|assinatura-local-de-teste"
    )
    # O assinador recebe os parâmetros 1 a 7, com os separadores (8º parâmetro da Tabela 7).
    chave = inf.get("Id", "")[3:]
    assert conteudos == [f"{chave}|3|2|04|10.00|2|11144477735"]


def test_nfce_offline_sem_certificado_para_assinar_o_qrcode_recusa() -> None:
    with pytest.raises(ErroDeNFe, match="assinar o QR Code"):
        gerar_nfe(
            _nota(
                tipo_emissao="9",
                dh_contingencia=datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
                justificativa_contingencia="SEFAZ sem resposta no PDV",
            )
        )


def test_nfce_modelo_invalido_recusa() -> None:
    with pytest.raises(ErroDeNFe, match="modelo"):
        _nota(modelo="99").validar()


def test_nfce_offline_com_tp_emis_invalido_recusa() -> None:
    with pytest.raises(ErroDeNFe, match="tpEmis"):
        _nota(tipo_emissao="4").validar()


def test_nfce_online_nao_assina_o_qrcode() -> None:
    """QR Code v3 on-line não tem assinatura (NT 2025.001, regra ZX02-330): o assinador nem é chamado."""

    def nao_chamar(conteudo: str) -> str:
        raise AssertionError(conteudo)

    raiz = etree.fromstring(gerar_nfe(_nota(), assinar_qrcode=nao_chamar))
    assert raiz.findtext("{*}infNFeSupl/{*}qrCode").endswith("|3|2")


def test_qrcode_offline_assinado_com_o_a1_confere_com_o_certificado_da_nota(
    certificado_local,
) -> None:
    from app.nfe.assinatura import gerar_e_assinar_nfe

    from tests.qrcode_offline import conferir_assinatura_do_qrcode

    assinada = gerar_e_assinar_nfe(
        _nota(
            tipo_emissao="9",
            dh_emissao=datetime(2026, 12, 4, 12, 0, 0),
            dh_contingencia=datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
            justificativa_contingencia="SEFAZ sem resposta no PDV",
        ),
        certificado_local,
    )
    conferir_assinatura_do_qrcode(assinada)


def test_nfce_assinada_valida_no_xsd_oficial(certificado_local) -> None:
    assinada = assinar_nfe(gerar_nfe(_nota()), certificado_local)
    schema = etree.XMLSchema(etree.parse(str(raiz_schemas() / "nfe-4.00" / "nfe_v4.00.xsd")))
    assert schema.validate(etree.fromstring(assinada)), str(schema.error_log)


@pytest.mark.parametrize("tipo_emissao", ["1", "9"])
def test_qrcode_v2_sem_csc_ou_fora_da_emissao_normal_recusa(tipo_emissao) -> None:
    """Defesa no gerador: o v2 só com o CSC do cofre e na emissão normal (a rota recusa antes de numerar)."""
    contingencia = (
        {
            "dh_contingencia": datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
            "justificativa_contingencia": "SEFAZ sem resposta no PDV",
        }
        if tipo_emissao == "9"
        else {}
    )
    nota = _nota(versao_qrcode="2", tipo_emissao=tipo_emissao, **contingencia)
    with pytest.raises(ErroDeNFe, match="QR Code v2 só na NFC-e de emissão normal"):
        gerar_nfe(nota, assinar_qrcode=lambda conteudo: "YQ==")
