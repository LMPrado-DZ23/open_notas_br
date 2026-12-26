"""Assinatura da NF-e: RSA-SHA1 e C14N inclusiva, porque o leiaute os exige.

**Isto não é escolha nossa.** O XSD oficial (`xmldsig-core-schema_v1.01.xsd`, que
acompanha o `nfe_v4.00.xsd`) declara os atributos como `fixed`:

    CanonicalizationMethod/@Algorithm = http://www.w3.org/TR/2001/REC-xml-c14n-20010315
    SignatureMethod/@Algorithm        = http://www.w3.org/2000/09/xmldsig#rsa-sha1

e o `Transform` só aceita `enveloped-signature` e a C14N inclusiva. Ou seja: SHA-256,
que é o padrão seguro e o que a NFS-e usa, **não valida** no schema da NF-e.

A montagem fica em `app.core.xmldsig_sha1`, comum ao ABRASF 2.04 e sem depender da política de SHA-1 do `signxml`.

Limite declarado: SHA-1 é criptograficamente quebrado para colisão. Para assinatura
digital com chave privada o risco prático é menor, mas não é zero — quem mantém o
leiaute é que decide, e a decisão não é nossa.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lxml import etree

from app.certificates.cofre import CertificadoA1
from app.core.xmldsig_sha1 import assinar_rsa_sha1
from app.nfse.signer import ErroAssinatura

if TYPE_CHECKING:
    from app.nfe.base import NotaFiscal


def _primeiro_com_id(raiz: etree._Element) -> etree._Element | None:
    for elemento in raiz.iter():
        if isinstance(elemento.tag, str) and elemento.get("Id"):
            return elemento
    return None


def assinar_nfe(xml: bytes, certificado: CertificadoA1) -> bytes:
    """Assina a NF-e no padrão que o leiaute 4.00 exige."""
    try:
        raiz = etree.fromstring(xml)
    except etree.XMLSyntaxError as exc:
        raise ErroAssinatura(f"NF-e mal formada para assinatura: {exc}") from exc

    alvo = _primeiro_com_id(raiz)
    if alvo is None:
        raise ErroAssinatura("NF-e sem atributo Id em infNFe")

    chave_pem, cadeia = certificado.material_para_assinatura()

    try:
        # Só o certificado folha: cadeia inteira no KeyInfo faz a SEFAZ recusar a assinatura.
        assinado = assinar_rsa_sha1(
            raiz, id_referencia=alvo.get("Id"), chave_pem=chave_pem, certificado_pem=cadeia[0]
        )
    except Exception as exc:  # `cryptography` e `lxml` levantam tipos próprios
        raise ErroAssinatura(f"falha ao assinar a NF-e ({type(exc).__name__})") from exc

    corpo = etree.tostring(etree.fromstring(etree.tostring(assinado)))
    return b'<?xml version="1.0" encoding="UTF-8"?>' + corpo


def gerar_e_assinar_nfe(nota: NotaFiscal, certificado: CertificadoA1) -> bytes:
    """Gera e assina a NF-e/NFC-e com o mesmo A1: o XML (`Signature`) e, na NFC-e off-line, o QR Code v3.

    Ponto único de quem gera e assina (`app.nfe.pedido`, `app.nfe.servico`, `app.contingencia.nfe`): a assinatura do
    QR Code sai do cofre aqui, nunca do pedido do cliente (NT 2025.001; DANFE NFC-e v6.0 §4.4.2, Tabela 7).
    """
    from app.contingencia.assinatura import assinar_texto
    from app.nfe.gerador import gerar_nfe

    def assinar_qrcode(conteudo: str) -> str:
        return assinar_texto(conteudo, certificado)

    return assinar_nfe(gerar_nfe(nota, assinar_qrcode=assinar_qrcode), certificado)
