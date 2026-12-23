"""O que o leiaute de NF-e e CT-e fixa na assinatura, para quem a confere (auditoria e `procNFe` recebido).

Só leitura de árvore: serve a `xml.etree` e a `lxml`, sem dependência.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
C14N = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
ENVELOPED = f"{NS_DSIG}enveloped-signature"
RSA_SHA1 = f"{NS_DSIG}rsa-sha1"
SHA1 = f"{NS_DSIG}sha1"

_REFERENCIA = f"{{{NS_DSIG}}}SignedInfo/{{{NS_DSIG}}}Reference"

#: `xmldsig-core-schema_v1.01.xsd`: caminho a partir de `Signature`, valores exigidos e o que dizer quando divergem.
_FIXADOS = (
    (
        f"{{{NS_DSIG}}}SignedInfo/{{{NS_DSIG}}}CanonicalizationMethod",
        [C14N],
        "CanonicalizationMethod não é C14N inclusiva 1.0",
    ),
    (
        f"{{{NS_DSIG}}}SignedInfo/{{{NS_DSIG}}}SignatureMethod",
        [RSA_SHA1],
        "SignatureMethod não é RSA-SHA1 exigido pelo leiaute",
    ),
    (
        f"{_REFERENCIA}/{{{NS_DSIG}}}DigestMethod",
        [SHA1],
        "DigestMethod não é SHA-1 exigido pelo leiaute",
    ),
    (
        f"{_REFERENCIA}/{{{NS_DSIG}}}Transforms/{{{NS_DSIG}}}Transform",
        sorted([ENVELOPED, C14N]),
        "Transforms não são enveloped-signature + C14N inclusiva",
    ),
)


def algoritmo_fora_do_leiaute(assinatura: Any) -> str | None:
    """O primeiro algoritmo da `Signature` que o XSD não permite, ou `None`."""
    for caminho, exigidos, mensagem in _FIXADOS:
        if sorted(no.get("Algorithm") or "" for no in assinatura.findall(caminho)) != exigidos:
            return mensagem
    return None


def instante_do_documento(recebimento: str | None, emissao: str | None = None) -> datetime | None:
    """Quando o certificado tinha de estar vigente: o recebimento pelo autorizador ou, sem protocolo, a emissão.

    Certificado A1 vale um ano e o documento é guardado por mais tempo: comparar com hoje recusaria nota autêntica.
    `None` quando nenhum dos dois é data e hora legível.
    """
    for valor in (recebimento, emissao):
        try:
            return datetime.fromisoformat(valor or "")
        except ValueError:
            continue
    return None
