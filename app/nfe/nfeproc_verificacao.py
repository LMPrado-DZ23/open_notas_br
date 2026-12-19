"""Verificação local de um ``nfeProc`` antes de persistir autorização.

Esta rotina prova somente integridade XMLDSig do ``NFe`` e coerência estrutural
do artefato. Ela não prova autorização SEFAZ, cadeia ICP-Brasil ou revogação.
O protocolo continua dependendo da procedência do transporte autorizado.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from lxml import etree
from signxml import DigestAlgorithm, SignatureConfiguration, SignatureMethod, XMLVerifier

from app.core.erro_seguro import falha_do_xsd
from app.nfe.validacao import MAX_XML_BYTES, _base, _parse_xml, _parser_seguro
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, forma_chave

NS_NFE = "http://www.portalfiscal.inf.br/nfe"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
_C14N = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
_ENVELOPED = "http://www.w3.org/2000/09/xmldsig#enveloped-signature"
_RSA_SHA1 = "http://www.w3.org/2000/09/xmldsig#rsa-sha1"
_SHA1 = "http://www.w3.org/2000/09/xmldsig#sha1"


class NfeProcInvalido(ValueError):
    """O ``nfeProc`` não pode ser aceito no caminho de reconciliação."""

    def __init__(self, motivo: str, detalhe: str) -> None:
        self.motivo = motivo
        self.detalhe = detalhe
        super().__init__(f"nfeProc inválido ({motivo}): {detalhe}")


@dataclass(frozen=True, slots=True)
class NfeProcVerificado:
    """Resultado de uma verificação local, sem afirmar autorização oficial."""

    chave: str
    tp_amb: str
    protocolo: str
    cstat: str
    digest_value: str
    xml_original: bytes
    autenticidade: Literal["integridade_xml_dsig"] = "integridade_xml_dsig"


@lru_cache(maxsize=8)
def _schema_proc(caminho: str) -> etree.XMLSchema:
    path = Path(caminho)
    if not path.is_file():
        raise NfeProcInvalido("xsd", f"schema procNFe não encontrado em {path}")
    try:
        documento = etree.parse(str(path), parser=_parser_seguro())
        return etree.XMLSchema(documento)
    except (OSError, etree.XMLSyntaxError, etree.XMLSchemaParseError) as exc:
        raise NfeProcInvalido("xsd", f"schema procNFe inválido: {exc}") from exc


def _erro(motivo: str, detalhe: str) -> NfeProcInvalido:
    return NfeProcInvalido(motivo, detalhe)


def _filho_unico(raiz: etree._Element, caminho: str, nome: str) -> etree._Element:
    encontrados = raiz.findall(caminho)
    if len(encontrados) != 1:
        raise _erro("estrutura", f"esperado exatamente um {nome}; encontrados {len(encontrados)}")
    return encontrados[0]


def _algoritmos(signature: etree._Element) -> None:
    canonical = _filho_unico(
        signature,
        f"{{{NS_DSIG}}}SignedInfo/{{{NS_DSIG}}}CanonicalizationMethod",
        "CanonicalizationMethod",
    )
    method = _filho_unico(
        signature, f"{{{NS_DSIG}}}SignedInfo/{{{NS_DSIG}}}SignatureMethod", "SignatureMethod"
    )
    digest = _filho_unico(
        signature,
        f"{{{NS_DSIG}}}SignedInfo/{{{NS_DSIG}}}Reference/{{{NS_DSIG}}}DigestMethod",
        "DigestMethod",
    )
    transforms = signature.findall(
        f"{{{NS_DSIG}}}SignedInfo/{{{NS_DSIG}}}Reference/{{{NS_DSIG}}}Transforms/{{{NS_DSIG}}}Transform"
    )
    permitidos = {_ENVELOPED, _C14N}
    if canonical.get("Algorithm") != _C14N:
        raise _erro("algoritmo", "CanonicalizationMethod não é C14N inclusiva 1.0")
    if method.get("Algorithm") != _RSA_SHA1:
        raise _erro("algoritmo", "SignatureMethod não é RSA-SHA1 exigido pela NF-e")
    if digest.get("Algorithm") != _SHA1:
        raise _erro("algoritmo", "DigestMethod não é SHA-1 exigido pela NF-e")
    if {item.get("Algorithm") for item in transforms} != permitidos or len(transforms) != 2:
        raise _erro("algoritmo", "Transforms não são enveloped-signature + C14N inclusiva")


def _certificado_embutido(signature: etree._Element) -> str:
    certificados = signature.findall(
        f".//{{{NS_DSIG}}}KeyInfo/{{{NS_DSIG}}}X509Data/{{{NS_DSIG}}}X509Certificate"
    )
    if len(certificados) != 1 or not certificados[0].text:
        raise _erro("assinatura", "assinatura sem exatamente um certificado X509 embutido")
    try:
        der = base64.b64decode("".join(certificados[0].text.split()), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise _erro("assinatura", "certificado X509 embutido inválido") from exc
    return (
        "-----BEGIN CERTIFICATE-----\n"
        + base64.b64encode(der).decode()
        + "\n-----END CERTIFICATE-----"
    )


def verificar_nfeproc(
    xml: bytes,
    *,
    chave_esperada: str,
    tp_amb_esperado: str,
    schemas_dir: Path | None = None,
) -> NfeProcVerificado:
    """Valida ``procNFe`` com XSD, vínculo estrutural e XMLDSig NF-e."""
    if len(xml) > MAX_XML_BYTES:
        raise _erro("tamanho", f"XML excede o limite de {MAX_XML_BYTES} bytes")
    try:
        raiz = _parse_xml(xml, contexto="procNFe")
    except Exception as exc:
        if isinstance(exc, NfeProcInvalido):
            raise
        raise _erro("xml_malformado", str(exc)) from exc

    base = _base(schemas_dir) / "nfe-4.00" / "procNFe_v4.00.xsd"
    try:
        _schema_proc(str(base)).assertValid(raiz)
    except NfeProcInvalido:
        raise
    except etree.DocumentInvalid as exc:
        detalhe = falha_do_xsd(exc.error_log[0]) if exc.error_log else str(exc)
        raise _erro("xsd", detalhe) from exc

    if raiz.tag != f"{{{NS_NFE}}}nfeProc" or raiz.get("versao") != "4.00":
        raise _erro("estrutura", "raiz nfeProc/versao inválida")
    nfe = _filho_unico(raiz, f"{{{NS_NFE}}}NFe", "NFe")
    inf = _filho_unico(nfe, f"{{{NS_NFE}}}infNFe", "infNFe")
    signatures = nfe.findall(f"{{{NS_DSIG}}}Signature")
    if len(signatures) != 1:
        raise _erro(
            "assinatura", f"esperada uma Signature direta em NFe; encontradas {len(signatures)}"
        )
    signature = signatures[0]
    ident = inf.get("Id") or ""
    chave = ident.removeprefix("NFe")
    if not ident.startswith("NFe") or not forma_chave(chave):
        raise _erro("estrutura", f"infNFe/@Id não contém chave NF-e ({MENSAGEM_CHAVE_INVALIDA})")
    if chave != chave_esperada:
        raise _erro("chave_divergente", "chave do infNFe diverge da chave esperada")
    if sum(1 for item in raiz.iter() if item.get("Id") == ident) != 1:
        raise _erro("estrutura", "Id assinado aparece mais de uma vez")
    referencia = _filho_unico(
        signature, f"{{{NS_DSIG}}}SignedInfo/{{{NS_DSIG}}}Reference", "Reference"
    )
    if referencia.get("URI") != f"#{ident}":
        raise _erro("estrutura", "Reference não aponta para o infNFe único")
    if signature.find(f"{{{NS_DSIG}}}Object") is not None:
        raise _erro("estrutura", "Signature/Object não é aceito no fluxo NF-e")
    _algoritmos(signature)

    tp_amb = inf.findtext(f"{{{NS_NFE}}}ide/{{{NS_NFE}}}tpAmb")
    if tp_amb != tp_amb_esperado:
        raise _erro("ambiente_divergente", "tpAmb do infNFe diverge do esperado")
    prot = _filho_unico(raiz, f"{{{NS_NFE}}}protNFe", "protNFe")
    inf_prot = _filho_unico(prot, f"{{{NS_NFE}}}infProt", "infProt")
    if inf_prot.findtext(f"{{{NS_NFE}}}chNFe") != chave:
        raise _erro("chave_divergente", "chNFe do protocolo diverge do infNFe")
    if inf_prot.findtext(f"{{{NS_NFE}}}tpAmb") != tp_amb_esperado:
        raise _erro("ambiente_divergente", "tpAmb do protocolo diverge do esperado")
    digest = signature.findtext(
        f"{{{NS_DSIG}}}SignedInfo/{{{NS_DSIG}}}Reference/{{{NS_DSIG}}}DigestValue"
    )
    dig_val = inf_prot.findtext(f"{{{NS_NFE}}}digVal")
    if not digest or dig_val != digest:
        raise _erro("digval_divergente", "digVal do protocolo diverge do DigestValue assinado")

    try:
        XMLVerifier().verify(
            nfe,
            x509_cert=_certificado_embutido(signature),
            expect_config=SignatureConfiguration(
                signature_methods=frozenset({SignatureMethod.RSA_SHA1}),
                digest_algorithms=frozenset({DigestAlgorithm.SHA1}),
            ),
        )
    except Exception as exc:
        raise _erro("assinatura", f"XMLDSig NF-e inválida: {type(exc).__name__}") from exc

    protocolo = inf_prot.findtext(f"{{{NS_NFE}}}nProt") or ""
    cstat = inf_prot.findtext(f"{{{NS_NFE}}}cStat") or ""
    return NfeProcVerificado(
        chave=chave,
        tp_amb=tp_amb_esperado,
        protocolo=protocolo,
        cstat=cstat,
        digest_value=digest,
        xml_original=xml,
    )


__all__ = ["NfeProcInvalido", "NfeProcVerificado", "verificar_nfeproc"]
