"""Assinatura XMLDSig *enveloped* com RSA-SHA1, digest SHA-1 e C14N 1.0 inclusiva: o que o leiaute oficial fixa.

O `xmldsig-core-schema_v1.01.xsd` de NF-e, NFC-e, CT-e, MDF-e e demais DF-e declara os três algoritmos como `fixed`, e o
manual ABRASF 2.04 (tabela XS01-XS21) pede os mesmos. Não há parâmetro de algoritmo: quem precisa de outro usa
`app.nfse.signer`.

Não passa pelo `signxml` porque a partir da 5.5.1 ele recusa assinar com SHA-1, sem opção pública que libere. Aqui só
`lxml` (C14N) e `cryptography` (RSA), e a política padrão de uma biblioteca não decide se o motor assina. A verificação
continua no `signxml`, com os algoritmos aceitos declarados em cada chamada.
"""

from __future__ import annotations

import base64

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import Encoding, load_pem_private_key
from lxml import etree

NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
C14N = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
ENVELOPED = f"{NS_DSIG}enveloped-signature"
RSA_SHA1 = f"{NS_DSIG}rsa-sha1"
SHA1 = f"{NS_DSIG}sha1"


def _copia(elemento: etree._Element) -> etree._Element:
    """Cópia como raiz de documento próprio, com os namespaces herdados.

    O C14N inclusivo do lxml sobre um subelemento emite `xmlns=""` falso nos filhos; sobre a cópia, não.
    """
    return etree.fromstring(etree.tostring(elemento, with_tail=False))


def _c14n(elemento: etree._Element) -> bytes:
    canonico: bytes = etree.tostring(
        _copia(elemento), method="c14n", exclusive=False, with_comments=False
    )
    return canonico


def _b64(dados: bytes) -> str:
    return base64.b64encode(dados).decode("ascii")


def assinar_rsa_sha1(
    raiz: etree._Element, *, id_referencia: str, chave_pem: str, certificado_pem: str
) -> etree._Element:
    """Cópia de `raiz` com a `Signature` como último filho, referenciando `#id_referencia`.

    `KeyInfo` leva só o certificado do signatário. `ValueError` quando o `Id` não existe ou se repete, ou quando a
    chave não é RSA.
    """
    assinado = _copia(raiz)
    alvos = [elemento for elemento in assinado.iter() if elemento.get("Id") == id_referencia]
    if len(alvos) != 1:
        raise ValueError(f"o Id a assinar aparece {len(alvos)} vez(es); esperado exatamente 1")
    chave = load_pem_private_key(chave_pem.encode("ascii"), password=None)
    if not isinstance(chave, rsa.RSAPrivateKey):
        raise ValueError("a assinatura RSA-SHA1 exige certificado com chave RSA")
    certificado = x509.load_pem_x509_certificate(certificado_pem.encode("ascii"))
    # SHA-1 aqui e no `SignatureValue`: fixado pelo XSD oficial.
    resumo = hashes.Hash(hashes.SHA1())  # nosec B303
    resumo.update(_c14n(alvos[0]))

    def no(pai: etree._Element, nome: str, **atributos: str) -> etree._Element:
        return etree.SubElement(pai, f"{{{NS_DSIG}}}{nome}", atributos)

    # Sem prefixo (`<Signature xmlns="...xmldsig#">`): os autorizadores recusam `ds:Signature`.
    assinatura = etree.SubElement(assinado, f"{{{NS_DSIG}}}Signature", nsmap={None: NS_DSIG})
    info = no(assinatura, "SignedInfo")
    no(info, "CanonicalizationMethod", Algorithm=C14N)
    no(info, "SignatureMethod", Algorithm=RSA_SHA1)
    referencia = no(info, "Reference", URI=f"#{id_referencia}")
    transformacoes = no(referencia, "Transforms")
    no(transformacoes, "Transform", Algorithm=ENVELOPED)
    no(transformacoes, "Transform", Algorithm=C14N)
    no(referencia, "DigestMethod", Algorithm=SHA1)
    no(referencia, "DigestValue").text = _b64(resumo.finalize())
    no(assinatura, "SignatureValue").text = _b64(
        chave.sign(_c14n(info), padding.PKCS1v15(), hashes.SHA1())  # nosec B303
    )
    dados_x509 = no(no(assinatura, "KeyInfo"), "X509Data")
    # Base64 em linhas de 64 colunas, como no PEM: o `KeyInfo` sai igual ao dos documentos já autorizados.
    linhas = certificado.public_bytes(Encoding.PEM).decode("ascii").splitlines(keepends=True)
    no(dados_x509, "X509Certificate").text = "".join(linhas[1:-1])
    return assinado
