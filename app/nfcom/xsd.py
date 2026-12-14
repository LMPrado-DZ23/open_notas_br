"""Validação nos XSD oficiais da NFCom (`src/notasbr/schemas/nfcom-1.00/`, bytes do pacote de liberação).

Um esquema por mensagem: o documento (`nfcom_v1.00.xsd`), o processado (`procNFCom`), o pedido de consulta
(`consSitNFCom`), o evento (`eventoNFCom` + `evCancNFCom` para o `detEvento`, que o primeiro aceita com
`processContents="skip"`) e o evento processado (`procEventoNFCom`). Lidos sem rede e sem entidades.
"""

from __future__ import annotations

from functools import cache

from lxml import etree

from app.core.schemas import raiz_schemas
from app.nfcom import REGRA_XSD, ErroNFCom

PASTA = "nfcom-1.00"
PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)


@cache
def esquema(nome: str) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(raiz_schemas() / PASTA / nome), PARSER))


def validar(xml: bytes | etree._Element, nome: str) -> None:
    """Valida no XSD `nome`; fora do leiaute é `ErroNFCom` com a primeira falha do validador."""
    documento = etree.fromstring(xml, PARSER) if isinstance(xml, bytes) else xml
    schema = esquema(nome)
    if not schema.validate(documento):
        erro = schema.error_log.last_error
        raise ErroNFCom(f"recusado por {nome}: {erro.message} (linha {erro.line})", regra=REGRA_XSD)


__all__ = ["PARSER", "PASTA", "esquema", "validar"]
