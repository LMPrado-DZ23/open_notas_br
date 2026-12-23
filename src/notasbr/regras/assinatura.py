"""Regras de assinatura digital (XMLDSig envelopado).

Duas camadas, com garantias bem diferentes:

1. **Estrutural** (sempre roda): existe ``Signature``? ``Reference/@URI`` aponta
   para o ``Id`` do documento? ``DigestValue``/``SignatureValue`` estão
   preenchidos e são base64 plausível?
2. **Criptográfica** (só com o extra ``notasbr[assinatura]``): o digest confere e
   a assinatura valida contra o certificado embutido.

**O que nem a camada 2 prova:** que o certificado pertence à ICP-Brasil, que não
está revogado, e que o emitente é quem diz ser. Cadeia de confiança não é
validada aqui. Isso está declarado nas limitações do relatório.

Os achados usam o caminho absoluto do elemento (``nfeProc/NFe/Signature``), não o
caminho relativo ao corpo, porque ``Signature`` é irmão de ``infNFe``.
"""

from __future__ import annotations

import base64
import binascii
from typing import TYPE_CHECKING, cast
from xml.etree import ElementTree as ET

from ..xml_util import local, namespace, texto
from ..xmldsig import NS_DSIG, algoritmo_fora_do_leiaute, instante_do_documento
from .base import Contexto, regra

if TYPE_CHECKING:
    from signxml import VerifyResult


def _assinatura(ctx: Contexto) -> ET.Element | None:
    """Elemento ``Signature`` do documento, se existir."""
    for elemento in ctx.raiz.iter():
        if local(elemento.tag) == "Signature":
            return elemento
    return None


def _descendente(pai: ET.Element, nome: str) -> ET.Element | None:
    for elemento in pai.iter():
        if local(elemento.tag) == nome:
            return elemento
    return None


@regra("ASSIN-001", "Documento assinado (elemento Signature presente)", ("nfe", "cte"))
def presenca(ctx: Contexto) -> None:
    assinatura = _assinatura(ctx)
    if assinatura is None:
        ctx.erro(
            "ASSIN-001",
            "documento sem elemento Signature: não há assinatura digital",
            "",
        )
        return
    ns = namespace(assinatura.tag)
    if ns != NS_DSIG:
        ctx.aviso_em(
            "ASSIN-001",
            f"namespace da Signature é {ns!r}, esperado {NS_DSIG!r}",
            assinatura,
            namespace=ns,
        )


@regra("ASSIN-002", "Reference aponta para o Id do documento", ("nfe", "cte"))
def referencia(ctx: Contexto) -> None:
    assinatura = _assinatura(ctx)
    if assinatura is None:
        ctx.pular("ASSIN-002", "documento sem Signature")
        return
    referencia_elem = _descendente(assinatura, "Reference")
    if referencia_elem is None:
        ctx.erro_em("ASSIN-002", "Signature sem elemento Reference", assinatura)
        return
    uri = referencia_elem.get("URI")
    id_documento = ctx.corpo.get("Id")
    if not uri:
        ctx.erro_em("ASSIN-002", "Reference sem atributo URI", referencia_elem)
        return
    if not id_documento:
        ctx.pular("ASSIN-002", "documento sem atributo Id para conferir")
        return
    if uri != f"#{id_documento}":
        ctx.erro_em(
            "ASSIN-002",
            f"Reference URI é {uri!r}, mas o Id do documento é {id_documento!r}",
            referencia_elem,
            uri=uri,
            id=id_documento,
        )


@regra("ASSIN-003", "DigestValue e SignatureValue preenchidos", ("nfe", "cte"))
def valores(ctx: Contexto) -> None:
    assinatura = _assinatura(ctx)
    if assinatura is None:
        ctx.pular("ASSIN-003", "documento sem Signature")
        return
    for nome in ("DigestValue", "SignatureValue"):
        elemento = _descendente(assinatura, nome)
        valor = texto(elemento)
        if valor is None:
            ctx.erro_em(
                "ASSIN-003",
                f"{nome} vazio ou ausente na Signature",
                elemento if elemento is not None else assinatura,
                campo=nome,
            )
            continue
        try:
            # XMLDSig quebra base64 em linhas de 64 colunas; validar sem remover espaços recusaria
            # qualquer assinatura formatada.
            decodificado = base64.b64decode("".join(valor.split()), validate=True)
        except (binascii.Error, ValueError):
            ctx.erro_em(
                "ASSIN-003",
                f"{nome} não é base64 válido",
                elemento,
                campo=nome,
            )
            continue
        # DigestValue é um hash (20/32/48/64 bytes). SignatureValue é o RSA cifrado: 128/256/384/512
        # bytes para 1024..4096 bits. Aplicar a lista de digest ao SignatureValue acusava toda
        # assinatura RSA-2048 válida.
        esperados = (20, 32, 48, 64) if nome == "DigestValue" else (128, 256, 384, 512)
        if len(decodificado) not in esperados:
            ctx.aviso_em(
                "ASSIN-003",
                f"{nome} decodifica para {len(decodificado)} bytes, tamanho atípico "
                "para SHA-1/SHA-256",
                elemento,
                campo=nome,
                bytes=len(decodificado),
            )


@regra("ASSIN-004", "Assinatura confere criptograficamente", ("nfe", "cte"))
def verificacao_criptografica(ctx: Contexto) -> None:
    """Verifica o XMLDSig contra o certificado embutido e que ele cobre o corpo que as outras regras leem."""
    assinatura = _assinatura(ctx)
    if assinatura is None:
        ctx.pular("ASSIN-004", "documento sem Signature")
        return

    try:  # imports opcionais: o núcleo não depende deles
        from cryptography import x509
        from cryptography.hazmat.primitives.serialization import Encoding
        from lxml import etree
        from signxml import (
            DigestAlgorithm,
            SignatureConfiguration,
            SignatureMethod,
            XMLVerifier,
        )
        from signxml.exceptions import InvalidCertificate
    except ImportError:
        ctx.pular(
            "ASSIN-004",
            "verificação criptográfica indisponível: instale notasbr[assinatura]",
        )
        return

    certificado = texto(_descendente(assinatura, "X509Certificate"))
    if not certificado:
        ctx.pular("ASSIN-004", "Signature sem X509Certificate; não há como verificar")
        return

    try:
        der = base64.b64decode("".join(certificado.split()), validate=True)
        certificado_obj = x509.load_der_x509_certificate(der)
        pem = certificado_obj.public_bytes(Encoding.PEM)
    except (binascii.Error, ValueError) as exc:
        ctx.erro_em(
            "ASSIN-004",
            f"certificado embutido não pôde ser lido: {exc}",
            assinatura,
        )
        return

    try:
        # Usar os bytes originais: `ET.tostring` reescreve prefixos de namespace e invalida o digest
        # C14N, fazendo toda assinatura válida parecer inválida (§95 fechado). Os bytes já passaram pelo
        # `parse_seguro` (sem DTD); o parser endurecido é a segunda trava, não a única.
        parser = etree.XMLParser(
            resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False
        )
        if ctx.bytes_originais is not None:
            raiz_lxml = etree.fromstring(ctx.bytes_originais, parser)
        else:
            raiz_lxml = etree.fromstring(ET.tostring(ctx.raiz), parser)
        # signxml aceita PEM como str; aqui o PEM vem como bytes de `public_bytes`.
        # O XSD da NF-e e do CT-e fixa RSA-SHA1 e digest SHA-1; o padrão da biblioteca os recusa.
        resultado = XMLVerifier().verify(
            raiz_lxml,
            x509_cert=pem.decode("ascii"),
            expect_config=SignatureConfiguration(
                expect_references=1,
                signature_methods=frozenset({SignatureMethod.RSA_SHA1}),
                digest_algorithms=frozenset({DigestAlgorithm.SHA1}),
                verification_time=instante_do_documento(
                    ctx.txt_raiz("protNFe/infProt/dhRecbto")
                    or ctx.txt_raiz("protCTe/infProt/dhRecbto"),
                    ctx.txt("ide/dhEmi"),
                ),
            ),
        )
    except InvalidCertificate as exc:
        ctx.erro_em(
            "ASSIN-004",
            f"certificado fora da validade na data do documento: {exc}",
            assinatura,
            erro=type(exc).__name__,
        )
        return
    except Exception as exc:  # a biblioteca levanta tipos próprios
        ctx.erro_em(
            "ASSIN-004",
            f"assinatura NÃO confere com o certificado embutido: {exc}",
            assinatura,
            erro=type(exc).__name__,
        )
        return

    # Uma `Reference` esperada: o `signxml` devolve um resultado, não a lista.
    conferido = cast("VerifyResult", resultado)
    divergencia = algoritmo_fora_do_leiaute(conferido.signature_xml)
    if divergencia is not None:
        ctx.erro_em("ASSIN-004", f"algoritmo fora do leiaute: {divergencia}", assinatura)
        return

    # O que foi assinado tem de ser o corpo que o resto da auditoria lê: um original escondido em outro ponto confere.
    # O `signxml` recusa `Id` repetido, então o mesmo `Id` é o mesmo elemento.
    id_documento = ctx.corpo.get("Id")
    assinado = conferido.signed_xml
    if not id_documento or assinado is None or assinado.get("Id") != id_documento:
        ctx.erro_em(
            "ASSIN-004",
            "a assinatura confere, mas não cobre o corpo do documento",
            assinatura,
            id=id_documento,
        )
        return

    ctx.info_em(
        "ASSIN-004",
        "assinatura íntegra contra o certificado embutido; cadeia ICP-Brasil não foi validada",
        assinatura,
    )


@regra("ASSIN-005", "Certificado do assinante presente", ("nfe", "cte"))
def certificado_presente(ctx: Contexto) -> None:
    assinatura = _assinatura(ctx)
    if assinatura is None:
        ctx.pular("ASSIN-005", "documento sem Signature")
        return
    if _descendente(assinatura, "X509Certificate") is None:
        ctx.aviso_em(
            "ASSIN-005",
            "Signature sem X509Certificate: não é possível conferir a autoria",
            assinatura,
        )
