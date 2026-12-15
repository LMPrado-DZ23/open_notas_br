"""Conferência da assinatura do QR Code v3 da NFC-e off-line com o certificado que assinou a nota.

Fonte: Manual de Padrões Técnicos do DANFE NFC-e e QR Code v6.0 §4.4.2, Tabela 7 (8º parâmetro: assinatura RSA
SHA-1, Base64, da concatenação dos parâmetros 1 a 7 com os separadores, "com o mesmo certificado digital que assina
a NFC-e"); NT 2025.001 §02.1 e regra ZX02-338 (rejeição 583 quando a assinatura difere do valor calculado).
"""

from __future__ import annotations

import base64

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from lxml import etree

NS = "http://www.portalfiscal.inf.br/nfe"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"


def conferir_assinatura_do_qrcode(xml_assinado: bytes) -> str:
    """Confere o 8º parâmetro do QR Code com a chave pública do `X509Certificate` da própria nota; devolve-o."""
    raiz = etree.fromstring(xml_assinado)
    qr = raiz.findtext(f"{{{NS}}}infNFeSupl/{{{NS}}}qrCode") or ""
    parametros = qr.split("?p=", 1)[1].split("|")
    assert len(parametros) == 8, parametros
    certificado_b64 = raiz.findtext(f".//{{{NS_DSIG}}}X509Certificate") or ""
    certificado = x509.load_der_x509_certificate(base64.b64decode(certificado_b64))
    publica = certificado.public_key()
    assert isinstance(publica, rsa.RSAPublicKey)
    # Levanta `InvalidSignature` se a assinatura não for dos parâmetros 1 a 7 com este certificado.
    publica.verify(
        base64.b64decode(parametros[7]),
        "|".join(parametros[:7]).encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA1(),  # nosec B303 - algoritmo fixado pelo manual
    )
    return parametros[7]
