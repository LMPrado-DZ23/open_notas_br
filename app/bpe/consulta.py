"""Consulta da situação do BP-e (`BPeConsulta`, MOC BP-e 1.00b, Visão Geral, §4.2) e status do serviço (§4.3).

Situação: pedido `consSitBPe` (tpAmb, xServ "CONSULTAR", chBPe), validado no XSD antes de sair. Retorno
`retConsSitBPe`: `cStat` da situação ("Final do Processamento": 100 autorizado, 101 cancelado, 102 substituído, 150
autorizado fora de prazo; 217 não consta), o `protBPe` e os eventos com protocolo (`procEventoBPe`, 0-N).

`Situacao.autorizacao` é o **protocolo da autorização** (o `infProt` traz 100 também no bilhete cancelado ou
substituído): prova de que o bilhete foi autorizado, nunca de que ainda vale. O que vale agora é `Situacao.cstat`.

Status: pedido `consStatServBPe` (tpAmb, xServ "STATUS"); retorno `retConsStatServBPe` com 107 ("Serviço em
Operação"), 108 ou 109 (paralisado), `dhRecbto`, `tMed`, `dhRetorno` e `xObs` (§4.3, "Final do Processamento").
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lxml import etree

from app.bpe import NS, VERSAO, xsd
from app.bpe.autorizacao import ResultadoBPe, interpretar_retorno
from app.core import servicos_soap
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP

SERVICO = servicos_soap.BPE_CONSULTA
SERVICO_STATUS = servicos_soap.BPE_STATUS
#: Situação cancelada ("101 - Cancelamento homologado", §7.1, "Final do Processamento").
CSTAT_CANCELADA = "101"
#: Situação substituída ("102 - Substituição do BP-e homologada", §4.2, "Final do Processamento").
CSTAT_SUBSTITUIDA = "102"
CSTAT_NAO_CONSTA = "217"
CSTAT_EM_OPERACAO = "107"
_NS = {"n": NS}
_PEDIDO = "n:eventoBPe/n:infEvento"
_RETORNO = "n:retEventoBPe/n:infEvento"


@dataclass(frozen=True, slots=True)
class EventoConsultado:
    tipo: str
    #: `None` quando o `nSeqEvento` não é número: evento fora do leiaute, que a consulta ignora com rastro.
    sequencia: int | None
    cstat: str
    protocolo: str | None
    xml: bytes


@dataclass(frozen=True, slots=True)
class Situacao:
    cstat: str
    motivo: str | None
    autorizacao: ResultadoBPe
    eventos: tuple[EventoConsultado, ...] = field(default_factory=tuple)
    #: `tpAmb` da resposta: o `retConsSitBPe` não repete a chave, e o ambiente é o que dá para conferir.
    ambiente: str | None = None


@dataclass(frozen=True, slots=True)
class Status:
    cstat: str
    motivo: str | None
    ambiente: str | None
    recebido_em: str | None
    tempo_medio_s: str | None
    retorno_previsto: str | None
    observacao: str | None

    @property
    def em_operacao(self) -> bool:
        return self.cstat == CSTAT_EM_OPERACAO


def _texto(no: etree._Element, caminho: str) -> str | None:
    return (no.findtext(caminho, namespaces=_NS) or "").strip() or None


def montar(*, chave: str, tp_amb: str) -> bytes:
    raiz = etree.Element(f"{{{NS}}}consSitBPe", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = tp_amb
    etree.SubElement(raiz, f"{{{NS}}}xServ").text = "CONSULTAR"
    etree.SubElement(raiz, f"{{{NS}}}chBPe").text = chave
    xml = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(xml, "consSitBPe_v1.00.xsd")
    return xml


def _sequencia(texto: str | None) -> int | None:
    """`nSeqEvento` (1 a 3 dígitos); o que não é número não derruba a consulta inteira."""
    return int(texto) if texto is not None and texto.isascii() and texto.isdigit() else None


def interpretar(raiz: etree._Element) -> Situacao:
    eventos = [
        EventoConsultado(
            tipo=_texto(proc, f"{_PEDIDO}/n:tpEvento") or "",
            sequencia=_sequencia(_texto(proc, f"{_PEDIDO}/n:nSeqEvento")),
            cstat=_texto(proc, f"{_RETORNO}/n:cStat") or "",
            protocolo=_texto(proc, f"{_RETORNO}/n:nProt"),
            xml=etree.tostring(proc),
        )
        for proc in raiz.findall("n:procEventoBPe", _NS)
    ]
    return Situacao(
        cstat=_texto(raiz, "n:cStat") or "",
        motivo=_texto(raiz, "n:xMotivo"),
        autorizacao=interpretar_retorno(raiz),
        eventos=tuple(eventos),
        ambiente=_texto(raiz, "n:tpAmb"),
    )


async def consultar(transporte: TransporteSOAP, *, url: str, chave: str, tp_amb: str) -> Situacao:
    resposta: RespostaSefaz = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=montar(chave=chave, tp_amb=tp_amb), servico=SERVICO
    )
    return interpretar(resposta.elemento)


def montar_status(*, tp_amb: str) -> bytes:
    raiz = etree.Element(f"{{{NS}}}consStatServBPe", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = tp_amb
    etree.SubElement(raiz, f"{{{NS}}}xServ").text = "STATUS"
    xml = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(xml, "consStatServBPe_v1.00.xsd")
    return xml


def interpretar_status(raiz: etree._Element) -> Status:
    return Status(
        cstat=_texto(raiz, "n:cStat") or "",
        motivo=_texto(raiz, "n:xMotivo"),
        ambiente=_texto(raiz, "n:tpAmb"),
        recebido_em=_texto(raiz, "n:dhRecbto"),
        tempo_medio_s=_texto(raiz, "n:tMed"),
        retorno_previsto=_texto(raiz, "n:dhRetorno"),
        observacao=_texto(raiz, "n:xObs"),
    )


async def status(transporte: TransporteSOAP, *, url: str, tp_amb: str) -> Status:
    resposta: RespostaSefaz = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=montar_status(tp_amb=tp_amb), servico=SERVICO_STATUS
    )
    return interpretar_status(resposta.elemento)


__all__ = [
    "CSTAT_CANCELADA",
    "CSTAT_EM_OPERACAO",
    "CSTAT_NAO_CONSTA",
    "CSTAT_SUBSTITUIDA",
    "SERVICO",
    "SERVICO_STATUS",
    "EventoConsultado",
    "Situacao",
    "Status",
    "consultar",
    "interpretar",
    "interpretar_status",
    "montar",
    "montar_status",
    "status",
]
