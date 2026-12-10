"""Assinatura ABRASF 2.04 conforme a tabela XS01-XS21 do manual (item 7.3.3)."""

from __future__ import annotations

import pytest
from app.certificates.cofre import CertificadoA1
from app.nfse.abrasf204.assinatura import ErroAssinaturaAbrasf, assinar
from app.nfse.abrasf204.esquema import NS_DSIG, NS_NFSE
from app.nfse.abrasf204.montagem import montar_gerar_nfse, montar_rps
from lxml import etree
from signxml import DigestAlgorithm, SignatureConfiguration, SignatureMethod, XMLVerifier

from tests.apoio_abrasf204 import rps_exemplo

D = {"ds": NS_DSIG}
CONFIG_SHA1 = SignatureConfiguration(
    signature_methods=frozenset({SignatureMethod.RSA_SHA1}),
    digest_algorithms=frozenset({DigestAlgorithm.SHA1}),
    location="./",
)


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


@pytest.fixture(scope="module")
def rps_assinado(certificado) -> etree._Element:
    return assinar(montar_rps(rps_exemplo()), certificado, id_referencia="rps1")


class TestParametrosDoManual:
    def test_algoritmos(self, rps_assinado) -> None:
        sig = rps_assinado.find("ds:Signature", D)
        assert sig.find("ds:SignedInfo/ds:CanonicalizationMethod", D).get("Algorithm") == (
            "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
        )
        assert sig.find("ds:SignedInfo/ds:SignatureMethod", D).get("Algorithm") == (
            "http://www.w3.org/2000/09/xmldsig#rsa-sha1"
        )
        ref = sig.find("ds:SignedInfo/ds:Reference", D)
        assert ref.get("URI") == "#rps1"
        assert [t.get("Algorithm") for t in ref.findall("ds:Transforms/ds:Transform", D)] == [
            "http://www.w3.org/2000/09/xmldsig#enveloped-signature",
            "http://www.w3.org/TR/2001/REC-xml-c14n-20010315",
        ]
        assert (
            ref.find("ds:DigestMethod", D).get("Algorithm")
            == "http://www.w3.org/2000/09/xmldsig#sha1"
        )

    def test_keyinfo_so_com_o_certificado(self, rps_assinado) -> None:
        key_info = rps_assinado.find("ds:Signature/ds:KeyInfo", D)
        assert [etree.QName(e).localname for e in key_info.iter() if e is not key_info] == [
            "X509Data",
            "X509Certificate",
        ]

    def test_signature_sem_prefixo_depois_do_inf(self, rps_assinado) -> None:
        assert [etree.QName(e).localname for e in rps_assinado] == [
            "InfDeclaracaoPrestacaoServico",
            "Signature",
        ]
        assert b"<Signature xmlns=" in etree.tostring(rps_assinado)

    def test_assinatura_confere_e_rps_assinado_valida_no_xsd(
        self, rps_assinado, certificado
    ) -> None:
        _, cadeia = certificado.material_para_assinatura()
        resultado = XMLVerifier().verify(
            etree.tostring(rps_assinado), x509_cert=cadeia[0], expect_config=CONFIG_SHA1
        )
        assert resultado.signed_xml.get("Id") == "rps1"
        envio = montar_gerar_nfse(rps_assinado)
        assert envio.find(f"{{{NS_NFSE}}}Rps/{{{NS_DSIG}}}Signature") is not None


class TestFalha:
    def test_erro_do_assinador_vira_erro_de_assinatura(self) -> None:
        class CertificadoQuebrado:
            def material_para_assinatura(self) -> tuple[bytes, list[str]]:
                return b"nao-e-chave", ["nao-e-certificado"]

        with pytest.raises(ErroAssinaturaAbrasf, match="#rps1"):
            assinar(montar_rps(rps_exemplo()), CertificadoQuebrado(), id_referencia="rps1")  # type: ignore[arg-type]
