"""Evento de cancelamento da NFCom (110111): pedido, assinatura, retorno e `procEventoNFCom`.

MOC NFCom 1.00a, Visão Geral:

- §3.6.1: o **único** evento do emitente é o cancelamento (110111); os demais (240140, 240150/240151, 240160 a
  240162, 240170) são do fisco, gerados na autorização de outros documentos;
- §5.1.1: `eventoNFCom` com `infEvento` (`Id` = "ID" + tpEvento + chave + nSeqEvento, 55 posições), cOrgao (UF da
  chave), tpAmb, CNPJ do autor, chNFCom, dhEvento, tpEvento, nSeqEvento e `detEvento` (`versaoEvento`), assinado;
- §6.1: `evCancNFCom` com descEvento "Cancelamento", nProt (16 dígitos) e xJust; regra L02 (rejeição 636): o
  `nSeqEvento` do cancelamento é sempre 1;
- §5.1.7: 135 registra e vincula, 136 registra sem vincular, 134 registra com a NFCom em outra situação; 631 é
  duplicidade (o evento já existe naquela sequência).

O `detEvento` é validado no `evCancNFCom_v1.00.xsd` e o pedido inteiro no `eventoNFCom_v1.00.xsd` (que aceita o
`detEvento` com `processContents="skip"`).
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from datetime import datetime

from lxml import etree

from app.core import servicos_soap
from app.core.fiscal import dh_emi
from app.core.xml_seguro import parser_endurecido
from app.nfcom import NS, VERSAO, xsd
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP

SERVICO = servicos_soap.NFCOM_RECEPCAO_EVENTO
TIPO_CANCELAMENTO = "110111"
SEQUENCIA_CANCELAMENTO = 1
#: MOC NFCom 1.00a §5.1.7: 135 vincula o evento à NFCom; 134 vincula a uma NFCom em situação diferente de
#: autorizada e 136 não vincula (NFCom inexistente). Os três são registro do evento; só o 135 cancela.
CSTAT_REGISTRADO = frozenset({"134", "135", "136"})
CSTAT_VINCULADO = "135"
CSTAT_DUPLICADO = "631"
MIN_JUSTIFICATIVA = 15
MAX_JUSTIFICATIVA = 255
_NS = {"n": NS}


@dataclass(frozen=True, slots=True)
class ResultadoEvento:
    cstat: str
    motivo: str | None
    ambiente: str | None
    chave: str | None
    tipo: str | None
    sequencia: str | None
    protocolo: str | None
    registro: str | None

    @property
    def registrado(self) -> bool:
        """Registro com prova: cStat de registro **e** protocolo de 16 dígitos."""
        return self.cstat in CSTAT_REGISTRADO and bool(
            self.protocolo and re.fullmatch(r"[0-9]{16}", self.protocolo)
        )


def montar_cancelamento(
    *, chave: str, cnpj: str, protocolo: str, justificativa: str, tp_amb: str, momento: datetime
) -> bytes:
    """Pedido de cancelamento sem assinatura; o `detEvento` já conferido no XSD do evento específico."""
    raiz = etree.Element(f"{{{NS}}}eventoNFCom", nsmap={None: NS}, versao=VERSAO)
    inf = etree.SubElement(raiz, f"{{{NS}}}infEvento")
    inf.set("Id", f"ID{TIPO_CANCELAMENTO}{chave}{SEQUENCIA_CANCELAMENTO:03d}")
    for tag, valor in (
        ("cOrgao", chave[:2]),
        ("tpAmb", tp_amb),
        ("CNPJ", cnpj),
        ("chNFCom", chave),
        ("dhEvento", dh_emi(momento)),
        ("tpEvento", TIPO_CANCELAMENTO),
        ("nSeqEvento", str(SEQUENCIA_CANCELAMENTO)),
    ):
        etree.SubElement(inf, f"{{{NS}}}{tag}").text = valor
    det = etree.SubElement(inf, f"{{{NS}}}detEvento", versaoEvento=VERSAO)
    cancelamento = etree.SubElement(det, f"{{{NS}}}evCancNFCom")
    etree.SubElement(cancelamento, f"{{{NS}}}descEvento").text = "Cancelamento"
    etree.SubElement(cancelamento, f"{{{NS}}}nProt").text = protocolo
    etree.SubElement(cancelamento, f"{{{NS}}}xJust").text = justificativa
    xsd.validar(etree.tostring(cancelamento), "evCancNFCom_v1.00.xsd")
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def assinar(xml: bytes, certificado) -> bytes:
    """Assinatura do leiaute (MOC §3.2.4) sobre `infEvento`, validada no `eventoNFCom_v1.00.xsd`."""
    from app.nfe.assinatura import assinar_nfe

    assinado = assinar_nfe(xml, certificado)
    xsd.validar(assinado, "eventoNFCom_v1.00.xsd")
    return assinado


def interpretar_retorno(raiz: etree._Element) -> ResultadoEvento:
    def campo(tag: str) -> str | None:
        valor = raiz.findtext(f"n:infEvento/n:{tag}", namespaces=_NS)
        return valor.strip() if valor and valor.strip() else None

    return ResultadoEvento(
        cstat=campo("cStat") or "",
        motivo=campo("xMotivo"),
        ambiente=campo("tpAmb"),
        chave=campo("chNFCom"),
        tipo=campo("tpEvento"),
        sequencia=campo("nSeqEvento"),
        protocolo=campo("nProt"),
        registro=campo("dhRegEvento"),
    )


def montar_proc(evento_assinado: bytes, retorno: etree._Element) -> bytes:
    """`procEventoNFCom` = evento assinado + `retEventoNFCom`, validado no XSD."""
    raiz = etree.Element(f"{{{NS}}}procEventoNFCom", nsmap={None: NS}, versao=VERSAO)
    raiz.append(etree.fromstring(evento_assinado, parser_endurecido()))
    raiz.append(copy.deepcopy(retorno))
    proc = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(proc, "procEventoNFCom_v1.00.xsd")
    return proc


async def enviar(transporte: TransporteSOAP, *, url: str, evento_assinado: bytes) -> RespostaSefaz:
    """Evento em XML puro (§3.4.1), sem compactação."""
    return await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=evento_assinado, servico=SERVICO
    )


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_REGISTRADO",
    "CSTAT_VINCULADO",
    "MAX_JUSTIFICATIVA",
    "MIN_JUSTIFICATIVA",
    "SERVICO",
    "TIPO_CANCELAMENTO",
    "ResultadoEvento",
    "assinar",
    "enviar",
    "interpretar_retorno",
    "montar_cancelamento",
    "montar_proc",
]
