"""Leitura segura e validação XSD das mensagens ABRASF 2.04.

Schema usado: a **errata** compilável `src/notasbr/schemas/abrasf-2.04-errata/nfse-v2-04-errata.xsd`,
derivada do oficial por `scripts/gerar_errata_abrasf_204.py` (diferença única e documentada em
`ORIGEM.md`). O oficial não compila no lxml; validar contra ele é impossível, e validar contra um schema
"parecido" escrito à mão seria inventar leiaute.

Manual de Orientação do Contribuinte 2.04, item 7.4.2: cada mensagem de pedido **deve** ser validada
pelo XSD antes do envio. Aqui a regra vale também para o retorno: resposta fora do leiaute não é
interpretada (ler campo de XML que não segue o schema é adivinhar).
"""

from __future__ import annotations

from functools import lru_cache
from typing import Final

from lxml import etree

from app.core.schemas import raiz_schemas

#: Namespace dos elementos da NFS-e (atributo `targetNamespace` do XSD oficial).
NS_NFSE: Final = "http://www.abrasf.org.br/nfse.xsd"
#: Namespace da assinatura (import do XSD oficial).
NS_DSIG: Final = "http://www.w3.org/2000/09/xmldsig#"
#: Versão do leiaute (`tsVersao`, manual 7.4.1: `versaoDados`).
VERSAO_LEIAUTE: Final = "2.04"

DIR_ERRATA: Final = raiz_schemas() / "abrasf-2.04-errata"
SCHEMA: Final = DIR_ERRATA / "nfse-v2-04-errata.xsd"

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
    """Parse seguro. Recusa DOCTYPE e corpo acima de `MAX_XML_BYTES` antes de parsear."""
    if len(xml) > MAX_XML_BYTES:
        raise ErroLeiauteAbrasf(f"{contexto}: XML excede {MAX_XML_BYTES} bytes")
    if b"<!DOCTYPE" in xml.upper():
        raise ErroLeiauteAbrasf(f"{contexto}: DOCTYPE não permitido")
    try:
        return etree.fromstring(xml, parser=parser_seguro())
    except etree.XMLSyntaxError as exc:
        raise ErroLeiauteAbrasf(f"{contexto}: XML malformado: {exc}") from exc


@lru_cache(maxsize=1)
def validador() -> etree.XMLSchema:
    """Compila a errata uma vez por processo (o arquivo é imutável entre deploys)."""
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
        erro = schema.error_log[0]
        raise ErroLeiauteAbrasf(
            f"{elemento} fora do XSD ABRASF 2.04: {erro.message} (linha {erro.line})"
        )
