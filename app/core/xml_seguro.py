"""Leitura de XML externo do motor (ADR 0013): um parser endurecido e a recusa de DTD pelo documento lido.

XML externo é o que chega de fora do processo: resposta de autorizador (SEFAZ, SEFIN, prefeitura), arquivo
enviado pelo cliente, documento recebido por distribuição. Ele é lido sempre do mesmo jeito:

- **parser endurecido**: sem resolver entidade, sem rede, sem carregar nem validar DTD, sem `huge_tree`;
- **DTD recusado pelo documento lido**, nunca por busca de bytes: `b"<!DOCTYPE"` não aparece num documento
  UTF-16 (`<\\x00!\\x00D\\x00...`), e a busca por bytes deixava esse DTD passar. Duas leituras decidem, as
  duas na codificação declarada pelo próprio documento:
  1. o **expat** para no `<!DOCTYPE`, antes de qualquer `<!ENTITY>` ser lida — a bomba de entidades é
     recusada como DTD, não como "XML inválido" depois que o libxml2 já trabalhou nela;
  2. o `docinfo` do documento que o libxml2 leu: cobre a codificação que o expat não conhece.

`tests/test_xml_seguro_inventario.py` varre o código e falha se uma leitura nova de XML não usar este parser.
"""

from __future__ import annotations

from xml.parsers import expat

from lxml import etree

from notasbr.xml_util import LIMITE_PADRAO_BYTES

#: Teto de bytes de qualquer XML externo: o mesmo da biblioteca (`notasbr.xml_util.parse_seguro`, 20 MiB).
#: Uma constante só — o motor e a biblioteca não podem discordar sobre o que é grande demais.
LIMITE_XML_EXTERNO_BYTES = LIMITE_PADRAO_BYTES


class XmlComDtd(ValueError):
    """O documento declara DOCTYPE (com ou sem subconjunto interno): XML fiscal nunca precisa disso."""


class XmlGrandeDemais(etree.XMLSyntaxError):
    """O documento passa do teto antes de qualquer leitura.

    É um `XMLSyntaxError` de propósito: todo chamador já traduz esse erro para o do seu domínio ("resposta
    mal formada", "XML inválido"...), então o teto vale em todas as portas sem `except` novo em cada uma.
    """

    def __init__(self, tamanho: int) -> None:
        super().__init__(
            f"XML de {tamanho} bytes excede o teto de {LIMITE_XML_EXTERNO_BYTES} bytes (ADR 0013)",
            0,
            0,
            0,
        )


class _Doctype(Exception):
    """Sinal interno da sonda: achou `<!DOCTYPE`."""


class _RaizAlcancada(Exception):
    """Sinal interno da sonda: chegou ao elemento raiz sem DOCTYPE (o DTD só pode vir antes dele)."""


def _achou_doctype(*_args: object) -> None:
    raise _Doctype


def _achou_raiz(*_args: object) -> None:
    raise _RaizAlcancada


def parser_endurecido(*, manter_cdata: bool = False) -> etree.XMLParser:
    """Parser novo a cada chamada (um `XMLParser` do lxml guarda estado de erro e não é para compartilhar).

    `manter_cdata`: o QR Code da DC-e vai em CDATA (Manual DC-e, Anexo I, regra ZX02-10, rejeição 813), e o padrão do
    lxml converte o CDATA em texto escapado ao reserializar.
    """
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        strip_cdata=not manter_cdata,
    )


def declara_doctype(dados: bytes) -> bool:
    """Sonda o prólogo com o expat: `True` no primeiro `<!DOCTYPE`, em UTF-8, UTF-16 ou Latin-1.

    Para no elemento raiz, então custa só o prólogo. Documento mal formado ou em codificação que o expat
    não lê (UTF-32, multibyte asiático: `ValueError`) devolve `False` aqui — o `docinfo` de
    `ler_xml_externo` é a segunda trava.
    """
    sonda = expat.ParserCreate()
    sonda.StartDoctypeDeclHandler = _achou_doctype
    sonda.StartElementHandler = _achou_raiz
    try:
        sonda.Parse(dados, True)
    except _Doctype:
        return True
    except (_RaizAlcancada, expat.ExpatError, ValueError):
        pass
    return False


def tem_dtd(raiz: etree._Element) -> bool:
    """`True` se o documento lido declarou DOCTYPE — o `docinfo` independe da codificação dos bytes."""
    return bool(raiz.getroottree().docinfo.doctype)


def ler_xml_externo(dados: bytes) -> etree._Element:
    """Lê `dados` com o parser endurecido e recusa DTD pelo documento lido.

    Levanta `etree.XMLSyntaxError` (mal formado, ou :class:`XmlGrandeDemais` acima do teto, conferido antes de
    qualquer leitura) ou :class:`XmlComDtd`; quem chama traduz para o erro do seu domínio.
    """
    if len(dados) > LIMITE_XML_EXTERNO_BYTES:
        raise XmlGrandeDemais(len(dados))
    if declara_doctype(dados):
        raise XmlComDtd("documento com DOCTYPE: recusado (ADR 0013)")
    raiz = etree.fromstring(dados, parser_endurecido())
    if tem_dtd(raiz):
        raise XmlComDtd("documento com DOCTYPE: recusado (ADR 0013)")
    return raiz
