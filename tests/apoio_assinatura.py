"""Asserção sobre o formato da assinatura que a SEFIN aceita."""

from __future__ import annotations

from lxml import etree


def assinatura_sem_prefixo(xml: bytes) -> bool:
    """True se há `Signature` sem prefixo de namespace: a SEFIN rejeita `</ds:Signature>` (E1228)."""
    for elemento in etree.fromstring(xml).iter():
        if etree.QName(elemento).localname == "Signature":
            return not elemento.prefix
    return False
