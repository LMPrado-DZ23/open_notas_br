"""Consulta da situação da NF3e por chave (`NF3eConsulta`, MOC NF3e 1.00a, Visão Geral §4.5).

Entrada `consSitNF3e` (DP01 a DP05: `tpAmb`, `xServ`=CONSULTAR, `chNF3e`), validada no XSD antes de sair.
Retorno `retConsSitNF3e` (DR01 a DR09), validado no XSD ao chegar: `cStat` 100/150 (autorizada), 101
(cancelamento homologado), 102 (substituição homologada) ou 217 (não consta), com o `protNF3e` e os
`procEventoNF3e` da nota. Consulta é leitura: nunca reenvia nada.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lxml import etree

from app.core import servicos_soap
from app.nf3e import (
    NS,
    SCHEMA_CONS_SIT,
    SCHEMA_RET_CONS_SIT,
    VERSAO,
    ErroNF3e,
    validar_no_schema,
)
from app.nfe.transporte import ClienteSefaz, TransporteSOAP

SERVICO = servicos_soap.NF3E_CONSULTA
CSTAT_NAO_CONSTA = "217"
#: Situações em que a nota foi autorizada e o `protNF3e` é o da autorização (§4.5, "Final do Processamento"):
#: 100/150 autorizada, 101 cancelamento homologado, 102 substituição homologada.
CSTAT_COM_AUTORIZACAO = frozenset({"100", "150", "101", "102"})


@dataclass(frozen=True, slots=True)
class EventoConsultado:
    tipo: str
    sequencia: int
    cstat: str
    protocolo: str | None
    proc_evento: bytes


@dataclass(frozen=True, slots=True)
class Situacao:
    cstat: str
    motivo: str | None
    #: `protNF3e` como veio (bytes), quando a nota existe no autorizador.
    protocolo_xml: bytes | None
    protocolo: str | None
    chave_protocolo: str | None
    eventos: tuple[EventoConsultado, ...] = field(default_factory=tuple)


def montar_cons_sit(*, chave: str, tp_amb: str) -> bytes:
    raiz = etree.Element(f"{{{NS}}}consSitNF3e", nsmap={None: NS})
    raiz.set("versao", VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = tp_amb
    etree.SubElement(raiz, f"{{{NS}}}xServ").text = "CONSULTAR"
    etree.SubElement(raiz, f"{{{NS}}}chNF3e").text = chave
    validar_no_schema(raiz, SCHEMA_CONS_SIT, rotulo="consSitNF3e")
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


def _texto(pai: etree._Element, caminho: str) -> str | None:
    return (pai.findtext(caminho, namespaces={"n": NS}) or "").strip() or None


def interpretar(elemento: etree._Element) -> Situacao:
    """Lê o `retConsSitNF3e` já validado no XSD."""
    validar_no_schema(elemento, SCHEMA_RET_CONS_SIT, rotulo="retConsSitNF3e")
    protocolo = elemento.find(f"{{{NS}}}protNF3e")
    eventos = tuple(
        EventoConsultado(
            # Obrigatórios no `TProcEvento` (o retorno já passou no XSD): o `or` só satisfaz o tipo.
            tipo=_texto(proc, "n:eventoNF3e/n:infEvento/n:tpEvento") or "",
            sequencia=int(_texto(proc, "n:eventoNF3e/n:infEvento/n:nSeqEvento") or "0"),
            cstat=_texto(proc, "n:retEventoNF3e/n:infEvento/n:cStat") or "",
            protocolo=_texto(proc, "n:retEventoNF3e/n:infEvento/n:nProt"),
            proc_evento=etree.tostring(proc),
        )
        for proc in elemento.iterfind(f"{{{NS}}}procEventoNF3e")
    )
    return Situacao(
        cstat=_texto(elemento, "n:cStat") or "",
        motivo=_texto(elemento, "n:xMotivo"),
        protocolo_xml=etree.tostring(protocolo) if protocolo is not None else None,
        protocolo=_texto(protocolo, "n:infProt/n:nProt") if protocolo is not None else None,
        chave_protocolo=_texto(protocolo, "n:infProt/n:chNF3e") if protocolo is not None else None,
        eventos=eventos,
    )


async def consultar(transporte: TransporteSOAP, *, url: str, chave: str, tp_amb: str) -> Situacao:
    """Pergunta a situação ao autorizador; protocolo de outra chave é resposta inválida, nunca gravada."""
    resposta = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=montar_cons_sit(chave=chave, tp_amb=tp_amb), servico=SERVICO
    )
    situacao = interpretar(resposta.elemento)
    if situacao.chave_protocolo not in (None, chave):
        raise ErroNF3e(
            f"consulta da chave {chave} devolveu protocolo de {situacao.chave_protocolo}"
        )
    return situacao


__all__ = [
    "CSTAT_COM_AUTORIZACAO",
    "CSTAT_NAO_CONSTA",
    "SERVICO",
    "EventoConsultado",
    "Situacao",
    "consultar",
    "interpretar",
    "montar_cons_sit",
]
