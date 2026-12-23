"""Verificação XMLDSig e XSD **independente** do código de produção, para as provas de integração da matriz.

Por que não usar `signxml.XMLVerifier`: é a mesma biblioteca que assina a NFS-e em produção (`app/nfse/signer.py`).
Um defeito compartilhado — canonicalização errada, referência para o elemento errado — passaria nos dois lados. Aqui a conferência é refeita só com `lxml` (C14N) e `cryptography` (RSA):

1. uma única `Signature`, com uma única `Reference` para um `Id` que existe uma vez no documento;
2. `DigestValue` recalculado sobre o elemento referenciado, canonicalizado pelo algoritmo declarado;
3. `X509Certificate` embutido igual, byte a byte, ao certificado de TESTE que o próprio teste gerou — sem isso,
   qualquer certificado autoassinado "verificaria";
4. `SignatureValue` conferido com a chave pública desse certificado sobre o `SignedInfo` canonicalizado.

O XSD também é carregado aqui direto do arquivo oficial versionado, sem passar pelos validadores de produção.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable
from functools import cache
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from lxml import etree

NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
RAIZ_SCHEMAS = Path(__file__).resolve().parent.parent / "src" / "notasbr" / "schemas"

_C14N: dict[str, tuple[bool, bool]] = {
    "http://www.w3.org/TR/2001/REC-xml-c14n-20010315": (False, False),
    "http://www.w3.org/TR/2001/REC-xml-c14n-20010315#WithComments": (False, True),
    "http://www.w3.org/2001/10/xml-exc-c14n#": (True, False),
    "http://www.w3.org/2001/10/xml-exc-c14n#WithComments": (True, True),
}
_DIGEST: dict[str, Callable[[bytes], hashlib._Hash]] = {
    "http://www.w3.org/2000/09/xmldsig#sha1": hashlib.sha1,
    "http://www.w3.org/2001/04/xmlenc#sha256": hashlib.sha256,
}
_ASSINATURA: dict[str, hashes.HashAlgorithm] = {
    "http://www.w3.org/2000/09/xmldsig#rsa-sha1": hashes.SHA1(),
    "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256": hashes.SHA256(),
}
_ENVELOPED = "http://www.w3.org/2000/09/xmldsig#enveloped-signature"


class AssinaturaInvalida(AssertionError):
    """A assinatura não se sustenta: o motivo diz qual das quatro conferências falhou."""


def _um(pai: etree._Element, caminho: str) -> etree._Element:
    achados = pai.findall(caminho)
    if len(achados) != 1:
        raise AssinaturaInvalida(f"esperado exatamente um {caminho}, achados {len(achados)}")
    return achados[0]


def _c14n(elemento: etree._Element, algoritmo: str) -> bytes:
    if algoritmo not in _C14N:
        raise AssinaturaInvalida(f"canonicalização não suportada: {algoritmo}")
    exclusivo, comentarios = _C14N[algoritmo]
    # Cópia como raiz de documento próprio, com os namespaces em escopo: o C14N inclusivo do lxml 6 /
    # libxml2 2.11 sobre um **subelemento** emite `xmlns=""` falso em cada filho de namespace padrão herdado
    # (medido: 127 declarações vazias numa NF-e). A cópia relida do texto preserva o que o C14N exige — os
    # namespaces herdados dos ancestrais, inclusive os não usados, que o `deepcopy` perde — sem o defeito.
    copia = etree.fromstring(etree.tostring(elemento, with_tail=False))
    return etree.tostring(copia, method="c14n", exclusive=exclusivo, with_comments=comentarios)


def verificar_assinatura(xml: bytes, certificado_der: bytes) -> etree._Element:
    """Confere a assinatura do XML contra o certificado esperado; devolve o elemento assinado."""
    raiz = etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True))
    assinatura = _um(raiz, f".//{{{NS_DSIG}}}Signature")
    info = _um(assinatura, f"{{{NS_DSIG}}}SignedInfo")
    referencia = _um(info, f"{{{NS_DSIG}}}Reference")

    uri = referencia.get("URI") or ""
    if not uri.startswith("#"):
        raise AssinaturaInvalida(f"Reference sem URI local: {uri!r}")
    alvos = [elemento for elemento in raiz.iter() if elemento.get("Id") == uri[1:]]
    if len(alvos) != 1:
        raise AssinaturaInvalida(f"Id {uri[1:]!r} aparece {len(alvos)} vezes no documento")
    alvo = alvos[0]
    if assinatura in alvo.iter():
        raise AssinaturaInvalida("assinatura dentro do elemento assinado: caso não coberto aqui")

    transformacoes = [
        t.get("Algorithm") or ""
        for t in referencia.findall(f"{{{NS_DSIG}}}Transforms/{{{NS_DSIG}}}Transform")
    ]
    desconhecidas = [t for t in transformacoes if t != _ENVELOPED and t not in _C14N]
    if desconhecidas:
        raise AssinaturaInvalida(f"transformação não suportada: {desconhecidas}")
    algoritmo_c14n = next(
        (t for t in transformacoes if t in _C14N),
        "http://www.w3.org/TR/2001/REC-xml-c14n-20010315",
    )
    metodo_digest = _um(referencia, f"{{{NS_DSIG}}}DigestMethod").get("Algorithm") or ""
    if metodo_digest not in _DIGEST:
        raise AssinaturaInvalida(f"digest não suportado: {metodo_digest}")
    calculado = _DIGEST[metodo_digest](_c14n(alvo, algoritmo_c14n)).digest()
    declarado = base64.b64decode(_um(referencia, f"{{{NS_DSIG}}}DigestValue").text or "")
    if calculado != declarado:
        raise AssinaturaInvalida("DigestValue não confere com o elemento assinado")

    no_certificado = _um(assinatura, f".//{{{NS_DSIG}}}X509Certificate")
    embutido = base64.b64decode("".join((no_certificado.text or "").split()))
    if embutido != certificado_der:
        raise AssinaturaInvalida("X509Certificate embutido não é o certificado do tenant")

    chave = x509.load_der_x509_certificate(certificado_der).public_key()
    if not isinstance(chave, rsa.RSAPublicKey):
        raise AssinaturaInvalida("certificado sem chave RSA")
    metodo = _um(info, f"{{{NS_DSIG}}}SignatureMethod").get("Algorithm") or ""
    if metodo not in _ASSINATURA:
        raise AssinaturaInvalida(f"método de assinatura não suportado: {metodo}")
    metodo_c14n = _um(info, f"{{{NS_DSIG}}}CanonicalizationMethod").get("Algorithm") or ""
    valor = base64.b64decode(
        "".join((_um(assinatura, f"{{{NS_DSIG}}}SignatureValue").text or "").split())
    )
    try:
        chave.verify(valor, _c14n(info, metodo_c14n), padding.PKCS1v15(), _ASSINATURA[metodo])
    except InvalidSignature as exc:
        raise AssinaturaInvalida(
            "SignatureValue não confere com a chave pública do certificado"
        ) from exc
    return alvo


def adulterar_um_byte(xml: bytes, marcador: bytes) -> bytes:
    """Troca o primeiro byte depois de `marcador` por outra letra — uma adulteração mínima e visível."""
    posicao = xml.index(marcador) + len(marcador)
    trocado = b"B" if xml[posicao : posicao + 1] == b"A" else b"A"
    return xml[:posicao] + trocado + xml[posicao + 1 :]


def certificado_der(pfx: bytes, senha: str) -> bytes:
    """DER do certificado folha de um PFX de teste, para fixar a verificação."""
    from cryptography.hazmat.primitives.serialization import Encoding, pkcs12

    _, certificado, _ = pkcs12.load_key_and_certificates(pfx, senha.encode())
    assert certificado is not None
    return certificado.public_bytes(Encoding.DER)


@cache
def _schema(relativo: str) -> etree.XMLSchema:
    caminho = RAIZ_SCHEMAS / relativo
    return etree.XMLSchema(etree.parse(str(caminho), etree.XMLParser(no_network=True)))


def erros_xsd(xml: bytes | etree._Element, relativo: str) -> list[str]:
    """Erros do XSD oficial versionado (vazio = válido). `relativo` é o caminho sob `src/notasbr/schemas`."""
    raiz = etree.fromstring(xml) if isinstance(xml, bytes) else xml
    schema = _schema(relativo)
    if schema.validate(raiz):
        return []
    return [f"{erro.line}: {erro.message}" for erro in schema.error_log]
