"""Estado com prova (ONB-030 a ONB-033): `autorizado` só existe com prova completa.

Prova de autorização de NF-e/NFC-e (ONB-031; MOC 7.0, itens 2.2.6.2, 4.3.5 e 5.2): `cStat` 100 ou 150,
protocolo `nProt` de 15 dígitos, chave de 44 posições com DV módulo 11 válido e o modelo certo nas
posições 21-22, `tpAmb` igual ao ambiente pedido e `dhRecbto`. Faltou qualquer peça: `situacao_incerta`,
nunca `autorizado`.
"""

from __future__ import annotations

import re
from datetime import datetime

from lxml import etree

from notasbr import chave as notasbr_chave
from notasbr.chave import forma_chave, modelo_da_chave

NS = "http://www.portalfiscal.inf.br/nfe"
CSTAT_AUTORIZADA = frozenset({"100", "150"})
#: Uso denegado (NF-e/NFC-e): MOC 7.0, tabela de códigos de retorno.
CSTAT_DENEGADA = frozenset({"110", "301", "302", "303"})
#: Duplicidade: a nota pode existir na autoridade. Não é rejeição nem autorização (ONB-030).
CSTAT_INCERTA = frozenset({"204", "539"})
CSTAT_PROCESSANDO = frozenset({"103", "105"})

#: XML guardado é lido sem entidades, sem rede e sem DTD (mesma política da ADR 0013).
PARSER_SEGURO = etree.XMLParser(
    resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False
)

CAMPOS_PROVA = ("cStat", "xMotivo", "nProt", "chave", "tpAmb", "dhRecbto", "digVal")


def chave_valida(chave: str | None, modelo: str) -> bool:
    """Forma da chave (CNPJ alfanumérico aceito), DV módulo 11 conferido e o modelo nas posições 21-22."""
    return (
        forma_chave(chave)
        and notasbr_chave.chave_valida(chave)
        and modelo_da_chave(chave) == modelo
    )


def prova_vazia() -> dict[str, str | None]:
    return dict.fromkeys(CAMPOS_PROVA)


def extrair_prova(xml_autorizado: str | None) -> dict[str, str | None]:
    """Lê o `infProt` do `nfeProc`. Campo ausente vira `None`, nunca string vazia (ONB-032)."""
    prova = prova_vazia()
    if not xml_autorizado:
        return prova
    raiz = etree.fromstring(xml_autorizado.encode("utf-8"), PARSER_SEGURO)
    inf = raiz.find(f".//{{{NS}}}infProt")
    if inf is None:
        return prova
    for campo, tag in (
        ("cStat", "cStat"),
        ("xMotivo", "xMotivo"),
        ("nProt", "nProt"),
        ("chave", "chNFe"),
        ("tpAmb", "tpAmb"),
        ("dhRecbto", "dhRecbto"),
        ("digVal", "digVal"),
    ):
        texto = (inf.findtext(f"{{{NS}}}{tag}") or "").strip()
        prova[campo] = texto or None
    return prova


def prova_completa(prova: dict[str, str | None], *, modelo: str, tp_amb: str) -> bool:
    return (
        prova["cStat"] in CSTAT_AUTORIZADA
        and bool(re.fullmatch(r"\d{15}", prova["nProt"] or ""))
        and chave_valida(prova["chave"], modelo)
        and prova["tpAmb"] == tp_amb
        and instante(prova["dhRecbto"]) is not None
    )


def instante(texto: str | None) -> datetime | None:
    """`dhRecbto`/`dhRegEvento` (ISO 8601 com fuso) em `datetime`; inválido ou sem fuso = `None`."""
    if not texto:
        return None
    try:
        valor = datetime.fromisoformat(texto)
    except ValueError:
        return None
    return valor if valor.tzinfo is not None else None


def estado_do_desfecho(*, cstat: str, autorizada: bool, prova_ok: bool) -> str:
    """Traduz o desfecho da autorização para o vocabulário da ONB-030."""
    if autorizada:
        return "autorizado" if prova_ok else "situacao_incerta"
    if cstat in CSTAT_PROCESSANDO:
        return "processando"
    if cstat in CSTAT_DENEGADA:
        return "denegado"
    if cstat in CSTAT_INCERTA:
        return "situacao_incerta"
    return "rejeitado"


__all__ = [
    "CAMPOS_PROVA",
    "chave_valida",
    "estado_do_desfecho",
    "extrair_prova",
    "instante",
    "prova_completa",
    "prova_vazia",
]
