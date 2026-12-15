"""Validação nos XSD oficiais da NFCom (`src/notasbr/schemas/nfcom-1.00/`, bytes do pacote de liberação).

Um esquema por mensagem: o documento (`nfcom_v1.00.xsd`), o processado (`procNFCom`), o pedido de consulta
(`consSitNFCom`), o evento (`eventoNFCom` + `evCancNFCom` para o `detEvento`, que o primeiro aceita com
`processContents="skip"`) e o evento processado (`procEventoNFCom`). A validação é a do núcleo comum
(`app.dfe_servicos.xsd`), com o perfil da NFCom.
"""

from __future__ import annotations

from lxml import etree

from app.dfe_servicos import xsd as _nucleo

PASTA = "nfcom-1.00"


def esquema(nome: str) -> etree.XMLSchema:
    return _nucleo.esquema(PASTA, nome)


def validar(xml: bytes | etree._Element, nome: str) -> None:
    """Valida no XSD `nome`; fora do leiaute é `ErroNFCom` com a primeira falha do validador."""
    from app.nfcom.perfil import PERFIL

    _nucleo.validar(PERFIL, xml, nome)


__all__ = ["PASTA", "esquema", "validar"]
