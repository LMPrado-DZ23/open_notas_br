"""Assinatura RSA-SHA1 dos DF-e e do ABRASF 2.04 (`app.core.xmldsig_sha1`), sem depender do `signxml` para assinar.

A conferência é a de `tests/verificacao_xmldsig.py`, que recalcula digest e assinatura só com `lxml` e `cryptography`,
e a do `XMLVerifier`, que precisa aceitar o resultado em toda versão da faixa do `pyproject.toml`.
"""

from __future__ import annotations

import ast
import base64
import hashlib
from pathlib import Path

import pytest
from app.certificates.cofre import CertificadoA1
from app.core.xmldsig_sha1 import NS_DSIG, assinar_rsa_sha1
from app.nfse import signer
from app.nfse.signer import assinar
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from lxml import etree
from signxml import DigestAlgorithm, SignatureConfiguration, SignatureMethod, XMLVerifier

from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.verificacao_xmldsig import (
    AssinaturaInvalida,
    adulterar_um_byte,
    certificado_der,
    verificar_assinatura,
)

RAIZ = Path(__file__).resolve().parents[1]
C14N = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
CONFIG = SignatureConfiguration(
    signature_methods=frozenset({SignatureMethod.RSA_SHA1}),
    digest_algorithms=frozenset({DigestAlgorithm.SHA1}),
)

DOCUMENTOS = {
    "simples": '<NFe xmlns="urn:n"><infNFe Id="A1"><x>1</x></infNFe></NFe>',
    # Namespace herdado e não usado, comentário, instrução de processamento e filho sem namespace: é o que muda o C14N.
    "namespaces_e_comentario": (
        '<NFe xmlns="urn:n" xmlns:k="urn:k">\n <infNFe b="2" a="1" Id="A1"><!-- c --><x>á &amp; é</x><?p i?>'
        '<z xmlns=""><w/></z></infNFe>\n</NFe>'
    ),
    "prefixado": '<n:NFe xmlns:n="urn:n"><n:infNFe Id="A1"><n:x> a </n:x></n:infNFe><n:sup/></n:NFe>',
}


@pytest.fixture(scope="module")
def pfx() -> bytes:
    return gerar_pfx()


@pytest.fixture(scope="module")
def material(pfx: bytes) -> dict[str, str]:
    chave, cadeia = CertificadoA1.de_pfx(pfx, SENHA.decode()).material_para_assinatura()
    return {"chave_pem": chave, "certificado_pem": cadeia[0]}


@pytest.fixture(scope="module")
def der(pfx: bytes) -> bytes:
    return certificado_der(pfx, SENHA.decode())


@pytest.mark.parametrize("documento", DOCUMENTOS.values(), ids=DOCUMENTOS)
def test_assinatura_confere_por_dois_verificadores(documento, material, der) -> None:
    raiz = etree.fromstring(documento)
    xml = etree.tostring(assinar_rsa_sha1(raiz, id_referencia="A1", **material))

    assert verificar_assinatura(xml, der).get("Id") == "A1"
    resultado = XMLVerifier().verify(
        xml, x509_cert=material["certificado_pem"], expect_config=CONFIG
    )
    assert resultado.signed_xml.get("Id") == "A1"
    assert raiz.find(f"{{{NS_DSIG}}}Signature") is None, "o elemento recebido não é alterado"


def test_digest_do_c14n_escrito_a_mao(material) -> None:
    """C14N 1.0 (W3C): namespace herdado entra mesmo sem uso, atributos em ordem, sem comentário e tag vazia aberta."""
    # O texto depois do elemento não é dele: fica fora do digest.
    documento = DOCUMENTOS["namespaces_e_comentario"].replace("</infNFe>", "</infNFe>fora")
    raiz = etree.fromstring(documento)
    assinado = assinar_rsa_sha1(raiz, id_referencia="A1", **material)
    canonico = (
        '<infNFe xmlns="urn:n" xmlns:k="urn:k" Id="A1" a="1" b="2"><x>á &amp; é</x><?p i?>'
        '<z xmlns=""><w></w></z></infNFe>'
    )
    esperado = base64.b64encode(hashlib.sha1(canonico.encode()).digest()).decode()
    assert assinado.findtext(f".//{{{NS_DSIG}}}DigestValue") == esperado


def test_byte_adulterado_nao_confere(material, der) -> None:
    raiz = etree.fromstring(DOCUMENTOS["simples"])
    xml = etree.tostring(assinar_rsa_sha1(raiz, id_referencia="A1", **material))

    with pytest.raises(AssinaturaInvalida, match="DigestValue"):
        verificar_assinatura(adulterar_um_byte(xml, b"<x>"), der)


def test_forma_exata_da_signature(material) -> None:
    """Ordem, atributos, ausência de prefixo e certificado em uma linha (MOC NF-e 7.0, p. 51 e 54)."""
    raiz = etree.fromstring(DOCUMENTOS["simples"])
    assinado = assinar_rsa_sha1(raiz, id_referencia="A1", **material)
    digest = assinado.findtext(f".//{{{NS_DSIG}}}DigestValue")
    valor = assinado.findtext(f".//{{{NS_DSIG}}}SignatureValue")
    certificado = "".join(material["certificado_pem"].splitlines()[1:-1])

    assert b"\n" not in etree.tostring(assinado)
    assert etree.tostring(assinado).decode() == (
        '<NFe xmlns="urn:n"><infNFe Id="A1"><x>1</x></infNFe>'
        f'<Signature xmlns="{NS_DSIG}"><SignedInfo><CanonicalizationMethod Algorithm="{C14N}"/>'
        f'<SignatureMethod Algorithm="{NS_DSIG}rsa-sha1"/><Reference URI="#A1"><Transforms>'
        f'<Transform Algorithm="{NS_DSIG}enveloped-signature"/><Transform Algorithm="{C14N}"/></Transforms>'
        f'<DigestMethod Algorithm="{NS_DSIG}sha1"/><DigestValue>{digest}</DigestValue></Reference></SignedInfo>'
        f"<SignatureValue>{valor}</SignatureValue><KeyInfo><X509Data><X509Certificate>{certificado}"
        "</X509Certificate></X509Data></KeyInfo></Signature></NFe>"
    )


@pytest.mark.parametrize(
    ("documento", "vezes"),
    [('<a><b Id="B2"/></a>', 0), ('<a><b Id="A1"/><c><d Id="A1"/></c></a>', 2)],
)
def test_id_ausente_ou_repetido_recusa(documento, vezes, material) -> None:
    with pytest.raises(ValueError, match=f"aparece {vezes} vez"):
        assinar_rsa_sha1(etree.fromstring(documento), id_referencia="A1", **material)


def test_chave_que_nao_e_rsa_recusa(material) -> None:
    chave = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()
    )
    with pytest.raises(ValueError, match="chave RSA"):
        assinar_rsa_sha1(
            etree.fromstring(DOCUMENTOS["simples"]),
            id_referencia="A1",
            chave_pem=chave.decode(),
            certificado_pem=material["certificado_pem"],
        )


def test_verificacao_da_nfse_nacional_so_aceita_sha256(pfx, material) -> None:
    certificado = CertificadoA1.de_pfx(pfx, SENHA.decode())
    dps = etree.fromstring('<DPS xmlns="urn:n"><infDPS Id="A1"><x/></infDPS></DPS>')

    assert signer.verificar(assinar(dps, certificado), certificado) is True
    em_sha1 = assinar_rsa_sha1(dps, id_referencia="A1", **material)
    assert signer.verificar(em_sha1, certificado) is False
    for assinatura, digest in (
        (SignatureMethod.RSA_SHA512, DigestAlgorithm.SHA256),
        (SignatureMethod.RSA_SHA256, DigestAlgorithm.SHA512),
    ):
        outro = assinar(dps, certificado, assinatura=assinatura, digest=digest)
        assert signer.verificar(outro, certificado) is False


def test_nenhuma_verificacao_herda_os_algoritmos_padrao_da_biblioteca() -> None:
    """Todo `XMLVerifier().verify` do produto declara `expect_config`, e toda configuração, os dois conjuntos."""
    verificacoes = 0
    faltas = []
    for pasta in ("app", "src"):
        for arquivo in (RAIZ / pasta).rglob("*.py"):
            fonte = arquivo.read_text(encoding="utf-8")
            if "signxml" not in fonte:
                continue
            for no in ast.walk(ast.parse(fonte)):
                if not isinstance(no, ast.Call):
                    continue
                alvo = ast.unparse(no.func)
                declarados = {k.arg for k in no.keywords}
                exigidos: set[str] = set()
                if alvo == "XMLVerifier().verify":
                    verificacoes += 1
                    exigidos = {"expect_config"}
                elif alvo == "SignatureConfiguration":
                    exigidos = {"signature_methods", "digest_algorithms"}
                if not exigidos <= declarados:
                    faltas.append(f"{arquivo.relative_to(RAIZ).as_posix()}:{no.lineno}")
    assert verificacoes == 3
    assert faltas == []
