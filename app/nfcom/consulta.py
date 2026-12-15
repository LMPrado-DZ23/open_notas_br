"""Consulta da situação da NFCom (`NFComConsulta`, MOC NFCom 1.00a, Visão Geral, §4.3).

Pedido `consSitNFCom` (tpAmb, xServ "CONSULTAR", chNFCom), validado no XSD antes de sair. Retorno `retConsSitNFCom`:
`cStat` da situação (§4.3.6: 100 autorizada, 101 cancelada, 102 substituída, 150 autorizada fora de prazo; 217 não
consta), o `protNFCom` e os eventos com protocolo (`procEventoNFCom`, 0-N) — inclusive os de marcação do fisco
(§3.6.2).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lxml import etree

from app.core import servicos_soap
from app.nfcom import NS, VERSAO, xsd
from app.nfcom.autorizacao import ResultadoNFCom, interpretar_retorno
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP

SERVICO = servicos_soap.NFCOM_CONSULTA
#: Situação cancelada (§4.3.6 e §6.1.3: "101 - Cancelamento homologado").
CSTAT_CANCELADA = "101"
CSTAT_NAO_CONSTA = "217"
_NS = {"n": NS}
_PEDIDO = "n:eventoNFCom/n:infEvento"
_RETORNO = "n:retEventoNFCom/n:infEvento"


@dataclass(frozen=True, slots=True)
class EventoConsultado:
    tipo: str
    sequencia: int
    cstat: str
    protocolo: str | None
    xml: bytes


@dataclass(frozen=True, slots=True)
class Situacao:
    cstat: str
    motivo: str | None
    autorizacao: ResultadoNFCom
    eventos: tuple[EventoConsultado, ...] = field(default_factory=tuple)


def montar(*, chave: str, tp_amb: str) -> bytes:
    raiz = etree.Element(f"{{{NS}}}consSitNFCom", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = tp_amb
    etree.SubElement(raiz, f"{{{NS}}}xServ").text = "CONSULTAR"
    etree.SubElement(raiz, f"{{{NS}}}chNFCom").text = chave
    xml = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(xml, "consSitNFCom_v1.00.xsd")
    return xml


def _sequencia(texto: str | None) -> int:
    """`nSeqEvento` do evento listado; fora do `TNSeqEvento` (o retorno não passa pelo XSD) vira 0, que nenhum
    evento usa: o evento não é tomado por nenhum outro."""
    valor = (texto or "").strip()
    return int(valor) if valor.isdigit() else 0


def interpretar(raiz: etree._Element) -> Situacao:
    autorizacao = interpretar_retorno(raiz)
    eventos = [
        EventoConsultado(
            tipo=(proc.findtext(f"{_PEDIDO}/n:tpEvento", namespaces=_NS) or "").strip(),
            sequencia=_sequencia(proc.findtext(f"{_PEDIDO}/n:nSeqEvento", namespaces=_NS)),
            cstat=(proc.findtext(f"{_RETORNO}/n:cStat", namespaces=_NS) or "").strip(),
            protocolo=(proc.findtext(f"{_RETORNO}/n:nProt", namespaces=_NS) or "").strip() or None,
            xml=etree.tostring(proc),
        )
        for proc in raiz.findall("n:procEventoNFCom", _NS)
    ]
    return Situacao(
        cstat=(raiz.findtext("n:cStat", namespaces=_NS) or "").strip(),
        motivo=(raiz.findtext("n:xMotivo", namespaces=_NS) or "").strip() or None,
        autorizacao=autorizacao,
        eventos=tuple(eventos),
    )


async def consultar(transporte: TransporteSOAP, *, url: str, chave: str, tp_amb: str) -> Situacao:
    resposta: RespostaSefaz = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=montar(chave=chave, tp_amb=tp_amb), servico=SERVICO
    )
    return interpretar(resposta.elemento)


__all__ = [
    "CSTAT_CANCELADA",
    "CSTAT_NAO_CONSTA",
    "SERVICO",
    "EventoConsultado",
    "Situacao",
    "consultar",
    "interpretar",
    "montar",
]
