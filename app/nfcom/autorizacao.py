"""Autorização da NFCom: lê o `retNFCom` e monta o `nfcomProc`.

MOC NFCom 1.00a, Visão Geral, §4.2: recepção **síncrona e sem lote** — o retorno já traz o desfecho. §4.2.6:
rejeição descarta a NFCom ("podendo ser corrigida e novamente transmitida"); autorização a grava, com protocolo.
§7.4: o protocolo tem **16** dígitos. Autorizado (`100`, ou `150` fora de prazo, regra G38) **só com** `protNFCom`
e `nProt`; `cStat` de autorização sem protocolo não é autorização (A5).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from lxml import etree

from app.core.xml_seguro import parser_endurecido
from app.nfcom import NS, VERSAO, xsd

CSTAT_AUTORIZADA = frozenset({"100", "150"})
#: Duplicidade (G39/G40, rejeições 539 e 204): a NFCom pode existir no autorizador — nem rejeição nem autorização.
CSTAT_INCERTA = frozenset({"204", "539"})
PROTOCOLO = re.compile(r"[0-9]{16}")
_NS = {"n": NS}


@dataclass(frozen=True, slots=True)
class ResultadoNFCom:
    cstat: str
    motivo: str | None
    chave: str | None
    protocolo: str | None
    protocolo_xml: bytes | None
    #: 	pAmb do infProt.
    ambiente: str | None = None

    @property
    def autorizada(self) -> bool:
        return (
            self.cstat in CSTAT_AUTORIZADA
            and self.protocolo_xml is not None
            and bool(self.protocolo and PROTOCOLO.fullmatch(self.protocolo))
        )

    def autoriza(self, *, chave: str, tp_amb: str) -> bool:
        """Autoriza **esta** NFCom neste ambiente: protocolo de outra chave ou de outro 	pAmb não é prova."""
        return self.autorizada and self.chave == chave and self.ambiente == tp_amb


def _texto(no: etree._Element, caminho: str) -> str | None:
    valor = no.findtext(caminho, namespaces=_NS)
    return valor.strip() if valor and valor.strip() else None


def interpretar_retorno(raiz: etree._Element) -> ResultadoNFCom:
    """`retNFCom` → desfecho. O `cStat` do `infProt`, quando existe, é o da NFCom (o externo é do serviço)."""
    cstat = _texto(raiz, "n:cStat") or ""
    motivo = _texto(raiz, "n:xMotivo")
    protocolo = raiz.find("n:protNFCom", _NS)
    # `infProt` é 1-1 no `TProtNFCom`, mas o retorno não passa pelo XSD: `protNFCom` sem ele não é protocolo.
    inf = protocolo.find("n:infProt", _NS) if protocolo is not None else None
    if protocolo is None or inf is None:
        return ResultadoNFCom(cstat, motivo, None, None, None)
    return ResultadoNFCom(
        cstat=_texto(inf, "n:cStat") or cstat,
        motivo=_texto(inf, "n:xMotivo") or motivo,
        chave=_texto(inf, "n:chNFCom"),
        protocolo=_texto(inf, "n:nProt"),
        protocolo_xml=etree.tostring(protocolo),
        ambiente=_texto(inf, "n:tpAmb"),
    )


def montar_proc(nfcom_assinada: bytes, protocolo_xml: bytes) -> bytes:
    """`nfcomProc` = NFCom assinada + `protNFCom` (`procNFCom_v1.00.xsd`), validado antes de sair."""
    raiz = etree.Element(f"{{{NS}}}nfcomProc", nsmap={None: NS}, versao=VERSAO)
    raiz.append(etree.fromstring(nfcom_assinada, parser_endurecido()))
    raiz.append(etree.fromstring(protocolo_xml, parser_endurecido()))
    proc = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(proc, "procNFCom_v1.00.xsd")
    return proc


__all__ = [
    "CSTAT_AUTORIZADA",
    "CSTAT_INCERTA",
    "ResultadoNFCom",
    "interpretar_retorno",
    "montar_proc",
]
