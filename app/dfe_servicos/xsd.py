"""Validação nos XSD oficiais do documento (`src/notasbr/schemas/<pasta>/`), lidos com o parser endurecido.

Um esquema por mensagem: o documento, o processado, o pedido de consulta e de status, o evento (o `detEvento` vai
no XSD do evento específico, que o genérico aceita com `processContents="skip"`) e o evento processado.
"""

from __future__ import annotations

from functools import cache

from lxml import etree

from app.core.erro_seguro import falha_do_xsd
from app.core.schemas import raiz_schemas
from app.core.xml_seguro import parser_endurecido
from app.dfe_servicos import Perfil


@cache
def esquema(pasta: str, nome: str) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(raiz_schemas() / pasta / nome), parser_endurecido()))


def validar(perfil: Perfil, xml: bytes | etree._Element, nome: str) -> None:
    """Valida no XSD `nome`; fora do leiaute é o erro do documento com a primeira falha do validador."""
    documento = etree.fromstring(xml, parser_endurecido()) if isinstance(xml, bytes) else xml
    schema = esquema(perfil.pasta_xsd, nome)
    if not schema.validate(documento):
        erro = schema.error_log.last_error
        raise perfil.erro(f"recusado por {nome}: {falha_do_xsd(erro)}", regra=perfil.regra_xsd)


__all__ = ["esquema", "validar"]
