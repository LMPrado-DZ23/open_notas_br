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
from signxml.exceptions import InvalidCertificate

from app.core.erro_seguro import falha_do_xsd
from app.nfe.validacao import MAX_XML_BYTES, _base, _parse_xml, _parser_seguro
from app.nfe.veredito import (
    CSTAT_AUTORIZADA,
    aparar_protocolo,
    sem_espaco,
    texto_do_protocolo,
    tirar_alertas,
)
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, forma_chave
from notasbr.xmldsig import NS_DSIG, algoritmo_fora_do_leiaute, instante_do_documento

NS_NFE = "http://www.portalfiscal.inf.br/nfe"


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
    divergencia = algoritmo_fora_do_leiaute(signature)
    if divergencia is not None:
        raise _erro("algoritmo", divergencia)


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


def inf_prot_de(protocolo_xml: bytes) -> etree._Element:
    """O `infProt` único de um `protNFe`."""
    return _filho_unico(
        _parse_xml(protocolo_xml, contexto="protNFe"), f"{{{NS_NFE}}}infProt", "infProt"
    )


def conferir_protocolo(inf_prot: etree._Element, *, tp_amb: str, digest: str | None) -> None:
    """O `infProt` é deste ambiente e, se traz o `digVal` (opcional no leiaute), do XML com este `DigestValue`.

    Conferência única do vínculo entre o protocolo e a nota: a da resposta síncrona (`app.nfe.servico`) e a do `nfeProc`
    trazido por consulta ou recibo (`verificar_nfeproc`)."""
    if texto_do_protocolo(inf_prot, "tpAmb") != tp_amb:
        raise _erro("ambiente_divergente", "tpAmb do protocolo diverge do esperado")
    dig_val = texto_do_protocolo(inf_prot, "digVal")
    if dig_val is not None and dig_val != digest:
        raise _erro("digval_divergente", "digVal do protocolo diverge do DigestValue assinado")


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
        raiz = aparar_protocolo(tirar_alertas(_parse_xml(xml, contexto="procNFe")))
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
    if texto_do_protocolo(inf_prot, "chNFe") != chave:
        raise _erro("chave_divergente", "chNFe do protocolo diverge do infNFe")
    digest = sem_espaco(
        signature.findtext(
            f"{{{NS_DSIG}}}SignedInfo/{{{NS_DSIG}}}Reference/{{{NS_DSIG}}}DigestValue"
        )
    )
    conferir_protocolo(inf_prot, tp_amb=tp_amb_esperado, digest=digest)
    if not digest or texto_do_protocolo(inf_prot, "digVal") is None:
        raise _erro("digval_divergente", "digVal do protocolo diverge do DigestValue assinado")
    protocolo = texto_do_protocolo(inf_prot, "nProt")
    cstat = texto_do_protocolo(inf_prot, "cStat")
    if not protocolo or cstat not in CSTAT_AUTORIZADA:
        raise _erro(
            "protocolo_nao_autoriza", "infProt sem nProt ou com cStat que não é autorização"
        )

    try:
        XMLVerifier().verify(
            nfe,
            x509_cert=_certificado_embutido(signature),
            expect_config=SignatureConfiguration(
                signature_methods=frozenset({SignatureMethod.RSA_SHA1}),
                digest_algorithms=frozenset({DigestAlgorithm.SHA1}),
                # A `Signature` conferida acima, filha direta de `NFe`; nenhuma outra.
                location="./",
                # Obrigatório no XSD do protocolo.
                verification_time=instante_do_documento(inf_prot.findtext(f"{{{NS_NFE}}}dhRecbto")),
            ),
        )
    except InvalidCertificate as exc:
        raise _erro("certificado", "certificado fora da validade na data do documento") from exc
    except Exception as exc:
        raise _erro("assinatura", f"XMLDSig NF-e inválida: {type(exc).__name__}") from exc

    return NfeProcVerificado(
        chave=chave,
        tp_amb=tp_amb_esperado,
        protocolo=protocolo,
        cstat=cstat,
        digest_value=digest,
        xml_original=xml,
    )


__all__ = ["NfeProcInvalido", "NfeProcVerificado", "conferir_protocolo", "verificar_nfeproc"]
