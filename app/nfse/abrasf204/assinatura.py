"""Assinatura XMLDSig no subconjunto exigido pelo manual ABRASF 2.04 (item 7.3.3).

Parâmetros tirados da tabela XS01-XS21 do manual, não do assinador da NFS-e Nacional:

- `CanonicalizationMethod`: `http://www.w3.org/TR/2001/REC-xml-c14n-20010315` (C14N 1.0 inclusiva);
- `SignatureMethod`: `http://www.w3.org/2000/09/xmldsig#rsa-sha1`;
- `Transform` (2-2): `enveloped-signature` e C14N 1.0;
- `DigestMethod`: `http://www.w3.org/2000/09/xmldsig#sha1`;
- `KeyInfo/X509Data/X509Certificate` só com o certificado do signatário. O manual manda **não**
  incluir `X509SubjectName`, `X509IssuerSerial`, `X509IssuerName`, `X509SerialNumber`, `X509SKI` e
  evitar `KeyValue`/`RSAKeyValue`.

Por que SHA-1: é o que o leiaute 2.04 (2018) fixa. A montagem é a de `app.core.xmldsig_sha1`, a mesma da NF-e. O
assinador da NFS-e Nacional (SHA-256) é outro (`app.nfse.signer`).

Onde a `Signature` fica: como filho do elemento passado, depois do elemento referenciado. É exatamente
o que o XSD pede em `tcDeclaracaoPrestacaoServico` (`InfDeclaracaoPrestacaoServico`, `Signature`),
`tcPedidoCancelamento` (`InfPedidoCancelamento`, `Signature`) e `EnviarLoteRps[Sincrono]Envio`
(`LoteRps`, `Signature`).

Não verificado contra fonte: a tabela do manual lista `Id` de `Signature` (XS02) sem dizer o valor
nem o formato. O atributo é opcional no XMLDSig e fica fora; está registrado como pendência.
"""

from __future__ import annotations

import logging

from lxml import etree

from app.certificates.cofre import CertificadoA1
from app.core.xmldsig_sha1 import assinar_rsa_sha1

logger = logging.getLogger(__name__)


class ErroAssinaturaAbrasf(Exception):
    """Falha ao assinar a mensagem: erro nosso (certificado, XML), não do município."""


def assinar(
    raiz: etree._Element, certificado: CertificadoA1, *, id_referencia: str
) -> etree._Element:
    """Assina `raiz` referenciando `#id_referencia` e devolve a árvore assinada, reparseada.

    O reparse garante que a `Signature` exista no namespace XMLDSig da árvore em memória — sem ele a
    validação XSD seguinte não a enxerga.
    """
    chave_pem, cadeia = certificado.material_para_assinatura()
    try:
        assinado = assinar_rsa_sha1(
            raiz, id_referencia=id_referencia, chave_pem=chave_pem, certificado_pem=cadeia[0]
        )
    except Exception as exc:  # `cryptography` e `lxml` levantam tipos próprios
        logger.warning("abrasf204_assinatura_falhou", extra={"id_referencia": id_referencia})
        raise ErroAssinaturaAbrasf(
            f"não foi possível assinar #{id_referencia} ({type(exc).__name__})"
        ) from exc
    return etree.fromstring(etree.tostring(assinado))
