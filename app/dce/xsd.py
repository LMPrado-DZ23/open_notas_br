"""Validação nos XSD oficiais da DC-e (`src/notasbr/schemas/dce-1.00/`, bytes do pacote de liberação).

Um esquema por mensagem: o documento (`dce_v1.00.xsd`), o processado (`procDCe`), os pedidos de consulta e de status,
o evento (`eventoDCe` + `evCancDCe` para o `detEvento`, que o primeiro aceita com `processContents="skip"`) e o evento
processado (`procEventoDCe`). Lidos com o parser endurecido de `app.core.xml_seguro`.

A mensagem do validador **não** sai na resposta: ela repete o valor recusado (um CPF, um nome), e a DC-e é quase
sempre de pessoa física. Sai o caminho do elemento e a linha.
"""

from __future__ import annotations

from functools import cache

from lxml import etree

from app.core.schemas import raiz_schemas
from app.core.xml_seguro import parser_endurecido
from app.dce import REGRA_XSD, ErroDCe

PASTA = "dce-1.00"


@cache
def esquema(nome: str) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(raiz_schemas() / PASTA / nome), parser_endurecido()))


def validar(xml: bytes | etree._Element, nome: str) -> None:
    """Valida no XSD `nome`; fora do leiaute é `ErroDCe` com o caminho da primeira falha (sem o valor)."""
    documento = etree.fromstring(xml, parser_endurecido()) if isinstance(xml, bytes) else xml
    schema = esquema(nome)
    if not schema.validate(documento):
        erro = schema.error_log.last_error
        raise ErroDCe(
            f"recusado por {nome}: elemento {_caminho(documento, erro.path)} fora do leiaute",
            regra=REGRA_XSD,
        )


def _caminho(documento: etree._Element, posicional: str | None) -> str:
    """`/DCe/infDCe/dest/xNome` a partir do caminho posicional do validador (`/*/*[1]/*[4]/*[2]`)."""
    achados = documento.xpath(posicional) if posicional else []
    if not achados:
        return posicional or "?"
    elemento = achados[0]
    nomes = [
        etree.QName(no).localname for no in (*reversed(list(elemento.iterancestors())), elemento)
    ]
    return "/" + "/".join(nomes)


__all__ = ["PASTA", "esquema", "validar"]
