"""Leitura segura e validação XSD das mensagens ABRASF 2.04.

Schema usado: a **errata** compilável `src/notasbr/schemas/abrasf-2.04-errata/nfse-v2-04-errata.xsd`,
derivada do oficial por `scripts/gerar_errata_abrasf_204.py` (diferença única e documentada em
`ORIGEM.md`). O oficial não compila no lxml; validar contra ele é impossível, e validar contra um schema
"parecido" escrito à mão seria inventar leiaute.

Manual de Orientação do Contribuinte 2.04, item 7.4.2: cada mensagem de pedido **deve** ser validada
pelo XSD antes do envio. Aqui a regra vale também para o retorno: resposta fora do leiaute não é
interpretada (ler campo de XML que não segue o schema é adivinhar).

Integridade: a errata é conferida por sha256 **na carga** (`validador`), contra os mesmos valores
registrados em `data/xsd_manifest.json` e em `ORIGEM.md` (teste amarra os três). O valor fica no código,
e não lido do manifesto, porque o manifesto é caminho relativo ao diretório de trabalho e não vai no
wheel; um schema alterado no disco não chega a validar nada.

DOCTYPE: o SOAP 1.1 (seção 3) proíbe declaração de tipo de documento numa mensagem, e o manual 2.04
(7.4) fixa UTF-8. A recusa é decidida pelo documento **já parseado** (`docinfo.doctype`), não por busca
de bytes, para valer em qualquer codificação (UTF-16 inclusive); o parser não carrega DTD nem expande
entidade.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from typing import Final

from lxml import etree

from app.core.erro_seguro import descrever_erro, falha_do_xsd
from app.core.schemas import raiz_schemas

#: Namespace dos elementos da NFS-e (atributo `targetNamespace` do XSD oficial).
NS_NFSE: Final = "http://www.abrasf.org.br/nfse.xsd"
#: Namespace da assinatura (import do XSD oficial).
NS_DSIG: Final = "http://www.w3.org/2000/09/xmldsig#"
#: Versão do leiaute (`tsVersao`, manual 7.4.1: `versaoDados`).
VERSAO_LEIAUTE: Final = "2.04"

DIR_ERRATA: Final = raiz_schemas() / "abrasf-2.04-errata"
SCHEMA: Final = DIR_ERRATA / "nfse-v2-04-errata.xsd"
XMLDSIG: Final = DIR_ERRATA / "xmldsig-core-schema20020212.xsd"
#: sha256 da errata e do XMLDSig ao lado (iguais aos de `data/xsd_manifest.json` e `ORIGEM.md`).
SHA256_SCHEMA = "0f98a13e31e40d3e9a868b33c8cb7d2ba01099e4af987ac740f854b90d73cc29"
SHA256_XMLDSIG = "8c9792a056aedcadfc95bf16f2d7448a35da40df71533e20aea37d0329980c48"

#: Teto de tamanho de mensagem lida. Lote síncrono de 50 RPS assinados cabe com folga; acima disso é
#: resposta anômala, e não vale a pena parsear um corpo gigante vindo de fora.
MAX_XML_BYTES: Final = 5 * 1024 * 1024


class ErroLeiauteAbrasf(Exception):
    """XML malformado, inseguro ou fora do leiaute ABRASF 2.04."""


def parser_seguro() -> etree.XMLParser:
    """Sem DTD, sem entidade, sem rede: o XML vem de prefeitura, não é confiável."""
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
    )


def ler_xml(xml: bytes, *, contexto: str) -> etree._Element:
    """Parse seguro. Recusa corpo acima de `MAX_XML_BYTES` e qualquer DOCTYPE, em qualquer codificação."""
    if len(xml) > MAX_XML_BYTES:
        raise ErroLeiauteAbrasf(f"{contexto}: XML excede {MAX_XML_BYTES} bytes")
    try:
        raiz = etree.fromstring(xml, parser=parser_seguro())
    except etree.XMLSyntaxError as exc:
        raise ErroLeiauteAbrasf(
            f"{contexto}: XML malformado ({descrever_erro(exc)}, linha {exc.lineno})"
        ) from exc
    if raiz.getroottree().docinfo.doctype:
        raise ErroLeiauteAbrasf(f"{contexto}: DOCTYPE não permitido")
    return raiz


@lru_cache(maxsize=1)
def validador() -> etree.XMLSchema:
    """Confere o sha256 da errata e a compila, uma vez por processo."""
    for arquivo, esperado in ((SCHEMA, SHA256_SCHEMA), (XMLDSIG, SHA256_XMLDSIG)):
        if hashlib.sha256(arquivo.read_bytes()).hexdigest() != esperado:
            raise ErroLeiauteAbrasf(
                f"sha256 de {arquivo.name} diverge do manifesto; schema não carregado"
            )
    return etree.XMLSchema(etree.parse(str(SCHEMA), parser=parser_seguro()))


def validar(raiz: etree._Element, *, elemento: str) -> None:
    """Valida `raiz` contra a errata e exige que ela seja o elemento global `elemento`.

    Conferir o nome da raiz importa: o XSD declara vários elementos globais, e uma resposta de
    cancelamento passaria "válida" no lugar de uma resposta de geração.
    """
    esperado = f"{{{NS_NFSE}}}{elemento}"
    if raiz.tag != esperado:
        raise ErroLeiauteAbrasf(f"raiz {raiz.tag!r} onde o leiaute exige {esperado!r}")
    schema = validador()
    if not schema.validate(raiz):
        raise ErroLeiauteAbrasf(
            f"{elemento} fora do XSD ABRASF 2.04: {falha_do_xsd(schema.error_log[0])}"
        )
