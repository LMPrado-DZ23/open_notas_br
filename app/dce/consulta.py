"""Consulta da situação da DC-e (`DCeConsulta`, Manual DC-e, Visão Geral, §5.2) e status do serviço (§5.3).

Pedido `consSitDCe` (tpAmb, xServ "CONSULTAR", chDCe), validado no XSD antes de sair. Retorno `retConsSitDCe`:
`cStat` da situação (§5.2.5: 100 "Autorizado o Uso", 101 "Cancelamento de DCe Homologado"; J04: 217 inexistente),
o `protDCe` e os eventos com protocolo (`procEventoDCe`, 0-N).

Status: `consStatServDCe` (tpAmb, cUF, xServ "STATUS"); §5.3.5: 107 em operação, 108 e 109 paralisado.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lxml import etree

from app.core import servicos_soap
from app.dce import NS, VERSAO, xsd
from app.dce.autorizacao import ResultadoDCe, interpretar_retorno
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP

SERVICO = servicos_soap.DCE_CONSULTA
SERVICO_STATUS = servicos_soap.DCE_STATUS
CSTAT_CANCELADA = "101"
CSTAT_NAO_CONSTA = "217"
CSTAT_EM_OPERACAO = "107"
_NS = {"d": NS}
_PEDIDO = "d:eventoDCe/d:infEvento"
_RETORNO = "d:retEventoDCe/d:infEvento"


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
    autorizacao: ResultadoDCe
    eventos: tuple[EventoConsultado, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class StatusServico:
    cstat: str
    motivo: str | None
    ambiente: str | None
    tempo_medio_s: int | None
    observacao: str | None

    @property
    def em_operacao(self) -> bool:
        return self.cstat == CSTAT_EM_OPERACAO


def _xml(raiz: etree._Element, nome: str) -> bytes:
    xml = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(xml, nome)
    return xml


def montar(*, chave: str, tp_amb: str) -> bytes:
    raiz = etree.Element(f"{{{NS}}}consSitDCe", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = tp_amb
    etree.SubElement(raiz, f"{{{NS}}}xServ").text = "CONSULTAR"
    etree.SubElement(raiz, f"{{{NS}}}chDCe").text = chave
    return _xml(raiz, "consSitDCe_v1.00.xsd")


def montar_status(*, tp_amb: str, cuf: str) -> bytes:
    raiz = etree.Element(f"{{{NS}}}consStatServDCe", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = tp_amb
    etree.SubElement(raiz, f"{{{NS}}}cUF").text = cuf
    etree.SubElement(raiz, f"{{{NS}}}xServ").text = "STATUS"
    return _xml(raiz, "consStatServDCe_v1.00.xsd")


def _texto(raiz: etree._Element, caminho: str) -> str | None:
    return (raiz.findtext(caminho, namespaces=_NS) or "").strip() or None


def interpretar(raiz: etree._Element) -> Situacao:
    eventos = [
        EventoConsultado(
            tipo=_texto(proc, f"{_PEDIDO}/d:tpEvento") or "",
            sequencia=int(_texto(proc, f"{_PEDIDO}/d:nSeqEvento") or "0"),
            cstat=_texto(proc, f"{_RETORNO}/d:cStat") or "",
            protocolo=_texto(proc, f"{_RETORNO}/d:nProt"),
            xml=etree.tostring(proc),
        )
        for proc in raiz.findall("d:procEventoDCe", _NS)
    ]
    return Situacao(
        cstat=_texto(raiz, "d:cStat") or "",
        motivo=_texto(raiz, "d:xMotivo"),
        autorizacao=interpretar_retorno(raiz),
        eventos=tuple(eventos),
    )


def interpretar_status(raiz: etree._Element) -> StatusServico:
    tempo = _texto(raiz, "d:tMed")
    return StatusServico(
        cstat=_texto(raiz, "d:cStat") or "",
        motivo=_texto(raiz, "d:xMotivo"),
        ambiente=_texto(raiz, "d:tpAmb"),
        tempo_medio_s=int(tempo) if tempo and tempo.isdigit() else None,
        observacao=_texto(raiz, "d:xObs"),
    )


async def consultar(transporte: TransporteSOAP, *, url: str, chave: str, tp_amb: str) -> Situacao:
    resposta: RespostaSefaz = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=montar(chave=chave, tp_amb=tp_amb), servico=SERVICO
    )
    return interpretar(resposta.elemento)


async def status(transporte: TransporteSOAP, *, url: str, tp_amb: str, cuf: str) -> StatusServico:
    resposta = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=montar_status(tp_amb=tp_amb, cuf=cuf), servico=SERVICO_STATUS
    )
    return interpretar_status(resposta.elemento)


__all__ = [
    "CSTAT_CANCELADA",
    "CSTAT_EM_OPERACAO",
    "CSTAT_NAO_CONSTA",
    "SERVICO",
    "SERVICO_STATUS",
    "EventoConsultado",
    "Situacao",
    "StatusServico",
    "consultar",
    "interpretar",
    "interpretar_status",
    "montar",
    "montar_status",
    "status",
]
