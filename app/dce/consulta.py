"""Consulta da situação da DC-e (`DCeConsulta`, Manual DC-e, Visão Geral, §5.2) e status do serviço (§5.3).

Pedido `consSitDCe` (tpAmb, xServ "CONSULTAR", chDCe), validado no XSD antes de sair. Retorno `retConsSitDCe`:
validado no XSD e conferido contra a chave e o ambiente perguntados:
`cStat` da situação (§5.2.5: 100 "Autorizado o Uso", 101 "Cancelamento de DCe Homologado"; J04: 217 inexistente),
o `protDCe` e os eventos com protocolo (`procEventoDCe`, 0-N).

**Eventos.** No `consSitDCeTiposBasico_v1.00.xsd` cada `procEventoDCe` do retorno é um invólucro com **um** `xs:any`
("Retornar procEventoDCe da versão correspondente do evento DCe autorizado"): lê-se o `procEventoDCe` (`TProcEvento`)
dentro dele. Cada um é lido à parte e conferido por quem grava: o que está fora do leiaute ou não prova é ignorado, com
rastro, e a consulta segue com o resto. Sem retorno real versionado, esta leitura não foi conferida
contra o autorizador.

Status: `consStatServDCe` (tpAmb, cUF, xServ "STATUS"); §5.3.5: 107 em operação, 108 e 109 paralisado.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass

from lxml import etree

from app.core import servicos_soap
from app.dce import NS, VERSAO, ErroDCe, xsd
from app.dce.autorizacao import RespostaForaDoLeiaute, ResultadoDCe, interpretar_retorno
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP

SERVICO = servicos_soap.DCE_CONSULTA
SERVICO_STATUS = servicos_soap.DCE_STATUS
CSTAT_CANCELADA = "101"
CSTAT_NAO_CONSTA = "217"
CSTAT_EM_OPERACAO = "107"
_NS = {"d": NS}
_EVENTO = "d:procEventoDCe"


@dataclass(frozen=True, slots=True)
class Situacao:
    cstat: str
    motivo: str | None
    autorizacao: ResultadoDCe
    #: Cada evento listado, como documento à parte e sem conferência: prova é com `app.dce.evento.prova_listada`.
    eventos: tuple[bytes, ...] = ()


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


def _eventos(raiz: etree._Element) -> tuple[bytes, ...]:
    """O que vem em cada invólucro (ou ele próprio, se o evento vier sem invólucro), um documento por evento: o `Id` é
    `xs:ID`, e dois iguais no mesmo documento fariam o segundo ser recusado."""
    return tuple(
        etree.tostring(proc, with_tail=False)
        for item in raiz.iterfind(_EVENTO, _NS)
        for proc in item.findall(_EVENTO, _NS) or [item]
    )


def interpretar(raiz: etree._Element) -> Situacao:
    return Situacao(
        cstat=_texto(raiz, "d:cStat") or "",
        motivo=_texto(raiz, "d:xMotivo"),
        autorizacao=interpretar_retorno(raiz),
        eventos=_eventos(raiz),
    )


def interpretar_status(raiz: etree._Element) -> StatusServico:
    tempo = _texto(raiz, "d:tMed")
    return StatusServico(
        cstat=_texto(raiz, "d:cStat") or "",
        motivo=_texto(raiz, "d:xMotivo"),
        ambiente=_texto(raiz, "d:tpAmb"),
        tempo_medio_s=int(tempo) if tempo and tempo.isascii() and tempo.isdigit() else None,
        observacao=_texto(raiz, "d:xObs"),
    )


def _conferido(raiz: etree._Element, nome: str) -> etree._Element:
    try:
        xsd.validar(raiz, nome)
    except ErroDCe as exc:
        raise RespostaForaDoLeiaute(str(exc)) from exc
    return raiz


async def consultar(transporte: TransporteSOAP, *, url: str, chave: str, tp_amb: str) -> Situacao:
    resposta: RespostaSefaz = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=montar(chave=chave, tp_amb=tp_amb), servico=SERVICO
    )
    raiz = resposta.elemento
    # Os eventos são conferidos um a um (`prova_listada`): um fora do leiaute não derruba a resposta.
    sem_eventos = copy.deepcopy(raiz)
    for item in sem_eventos.findall(_EVENTO, _NS):
        sem_eventos.remove(item)
    _conferido(sem_eventos, "retConsSitDCe_v1.00.xsd")
    if _texto(raiz, "d:tpAmb") != tp_amb or _texto(raiz, "d:chDCe") != chave:
        raise RespostaForaDoLeiaute("a resposta da consulta é de outra DC-e ou de outro ambiente")
    return interpretar(raiz)


async def status(transporte: TransporteSOAP, *, url: str, tp_amb: str, cuf: str) -> StatusServico:
    resposta = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=montar_status(tp_amb=tp_amb, cuf=cuf), servico=SERVICO_STATUS
    )
    return interpretar_status(_conferido(resposta.elemento, "retConsStatServDCe_v1.00.xsd"))


__all__ = [
    "CSTAT_CANCELADA",
    "CSTAT_EM_OPERACAO",
    "CSTAT_NAO_CONSTA",
    "SERVICO",
    "SERVICO_STATUS",
    "Situacao",
    "StatusServico",
    "consultar",
    "interpretar",
    "interpretar_status",
    "montar",
    "montar_status",
    "status",
]
