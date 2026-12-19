"""Validação nos XSD oficiais do BP-e (`src/notasbr/schemas/bpe-1.00/`, bytes do pacote de liberação).

Um esquema por mensagem: o bilhete (`bpe_v1.00.xsd`), o processado (`procBPe`), o pedido de consulta (`consSitBPe`),
o de status (`consStatServBPe`), o evento (`eventoBPe` + o XSD do `detEvento`, que o primeiro aceita com
`processContents="skip"`) e o evento processado (`procEventoBPe`). Lidos sem rede e sem entidades.
"""

from __future__ import annotations

from functools import cache

from lxml import etree

from app.bpe import REGRA_XSD, ErroBPe
from app.core.erro_seguro import falha_do_xsd
from app.core.schemas import raiz_schemas
from app.core.xml_seguro import parser_endurecido

PASTA = "bpe-1.00"


def parser() -> etree.XMLParser:
    """Parser endurecido (ADR 0013), novo a cada chamada: o `XMLParser` do lxml guarda estado de erro."""
    return parser_endurecido()


@cache
def esquema(nome: str) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(raiz_schemas() / PASTA / nome), parser()))


def validar(xml: bytes | etree._Element, nome: str) -> None:
    """Valida no XSD `nome`; fora do leiaute é `ErroBPe` com a primeira falha do validador."""
    documento = etree.fromstring(xml, parser()) if isinstance(xml, bytes) else xml
    schema = esquema(nome)
    if not schema.validate(documento):
        erro = schema.error_log.last_error
        raise ErroBPe(f"recusado por {nome}: {falha_do_xsd(erro)}", regra=REGRA_XSD)


__all__ = ["PASTA", "esquema", "parser", "validar"]
