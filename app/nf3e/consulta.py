"""Consulta da situação da NF3e por chave (`NF3eConsulta`, MOC NF3e 1.00a, Visão Geral §4.5).

Entrada `consSitNF3e` (DP01 a DP05: `tpAmb`, `xServ`=CONSULTAR, `chNF3e`), validada no XSD antes de sair.
Retorno `retConsSitNF3e` (DR01 a DR09), validado no XSD ao chegar: `cStat` 100/150 (autorizada), 101
(cancelamento homologado), 102 (substituição homologada), 110 (ajuste homologado) ou 217 (não consta), com o `protNF3e` e os
`procEventoNF3e` da nota. Consulta é leitura: nunca reenvia nada.

**Eventos.** No `consSitNF3eTiposBasico_v1.00.xsd` cada `procEventoNF3e` do retorno é um invólucro com **um**
`xs:any` ("Retornar procEventoNF3e da versão correspondente do evento NF-3e autorizado"). O conteúdo aceito como
prova é o que o XSD permite e o documenta: um `procEventoNF3e` (`TProcEvento`) dentro do invólucro, validado no
`procEventoNF3e_v1.00.xsd`; outro conteúdo não é prova e é ignorado. Sem retorno real versionado, esta leitura do
XSD não foi conferida contra o autorizador. Estar no leiaute não basta: quem grava confere a identidade do evento com
`app.nf3e.evento.conferir_prova`, a mesma da resposta direta.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from lxml import etree

from app.core import servicos_soap
from app.nf3e import (
    NS,
    SCHEMA_CONS_SIT,
    SCHEMA_CONS_STAT,
    SCHEMA_PROC_EVENTO,
    SCHEMA_RET_CONS_SIT,
    VERSAO,
    ErroNF3e,
    ler_xml,
    validar_no_schema,
)
from app.nfe.transporte import ClienteSefaz, TransporteSOAP

SERVICO = servicos_soap.NF3E_CONSULTA
CSTAT_NAO_CONSTA = "217"
#: Situações em que a nota foi autorizada e o `protNF3e` é o da autorização (§4.5, "Final do Processamento"):
#: 100/150 autorizada, 101 cancelamento homologado, 102 substituição homologada, 110 ajuste homologado (na NF-e o 110 é
#: denegação; aqui não).
CSTAT_COM_AUTORIZACAO = frozenset({"100", "150", "101", "102", "110"})


@dataclass(frozen=True, slots=True)
class EventoConsultado:
    tipo: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str | None
    proc_evento: bytes


@dataclass(frozen=True, slots=True)
class Situacao:
    ambiente: str | None
    cstat: str
    motivo: str | None
    #: `protNF3e` como veio (bytes), quando a nota existe no autorizador.
    protocolo_xml: bytes | None
    protocolo: str | None
    chave_protocolo: str | None
    eventos: tuple[EventoConsultado, ...] = field(default_factory=tuple)
    #: Eventos listados fora do leiaute oficial: não provam nada, mas também não permitem dizer que um evento falta.
    ilegiveis: int = 0
    #: Pedidos do `/v2` que ficaram `nao_registrado` ao gravar os eventos: a sequência é de evento de outro sistema.
    pedidos_soltos: frozenset[uuid.UUID] = frozenset()

    def pode_listar(self, tipo: str, sequencia: int | None) -> bool:
        """A resposta fala deste evento, com prova ou sem, ou tem um que não se lê: ele não está ausente. Sem a
        `sequencia`, vale qualquer evento do `tipo`."""
        return self.ilegiveis > 0 or any(
            e.tipo == tipo and sequencia in (None, e.sequencia) for e in self.eventos
        )


def montar_cons_sit(*, chave: str, tp_amb: str) -> bytes:
    raiz = etree.Element(f"{{{NS}}}consSitNF3e", nsmap={None: NS})
    raiz.set("versao", VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = tp_amb
    etree.SubElement(raiz, f"{{{NS}}}xServ").text = "CONSULTAR"
    etree.SubElement(raiz, f"{{{NS}}}chNF3e").text = chave
    validar_no_schema(raiz, SCHEMA_CONS_SIT, rotulo="consSitNF3e")
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


def montar_status(*, tp_amb: str) -> bytes:
    """`consStatServNF3e` (EP01 a EP04, §4.6)."""
    raiz = etree.Element(f"{{{NS}}}consStatServNF3e", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = tp_amb
    etree.SubElement(raiz, f"{{{NS}}}xServ").text = "STATUS"
    validar_no_schema(raiz, SCHEMA_CONS_STAT, rotulo="consStatServNF3e")
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


def _texto(pai: etree._Element, caminho: str) -> str | None:
    return (pai.findtext(caminho, namespaces={"n": NS}) or "").strip() or None


def _evento(proc: etree._Element) -> EventoConsultado:
    """`procEventoNF3e` (`TProcEvento`) validado no XSD; os campos lidos são obrigatórios nele.

    Lido à parte do retorno: `Id` é `xs:ID`, e dois eventos com o mesmo no documento fariam o segundo ser recusado.
    """
    proc = ler_xml(etree.tostring(proc, with_tail=False))
    validar_no_schema(proc, SCHEMA_PROC_EVENTO, rotulo="procEventoNF3e")
    return EventoConsultado(
        tipo=_texto(proc, "n:eventoNF3e/n:infEvento/n:tpEvento") or "",
        sequencia=int(_texto(proc, "n:eventoNF3e/n:infEvento/n:nSeqEvento") or "0"),
        cstat=_texto(proc, "n:retEventoNF3e/n:infEvento/n:cStat") or "",
        motivo=_texto(proc, "n:retEventoNF3e/n:infEvento/n:xMotivo"),
        protocolo=_texto(proc, "n:retEventoNF3e/n:infEvento/n:nProt"),
        proc_evento=etree.tostring(proc),
    )


def interpretar(elemento: etree._Element) -> Situacao:
    """Lê o `retConsSitNF3e`, validado no XSD ao chegar."""
    validar_no_schema(elemento, SCHEMA_RET_CONS_SIT, rotulo="retConsSitNF3e")
    protocolo = elemento.find(f"{{{NS}}}protNF3e")
    # Cada invólucro lista um evento (`xs:any`, 1-1): o que vem dentro e não é `TProcEvento` válido não prova nada, mas
    # também não deixa dizer que o evento falta. O `*` não traz comentário.
    eventos: list[EventoConsultado] = []
    ilegiveis = 0
    for proc in elemento.iterfind(f"{{{NS}}}procEventoNF3e/*"):
        try:
            eventos.append(_evento(proc))
        except ErroNF3e:
            ilegiveis += 1
    return Situacao(
        ambiente=_texto(elemento, "n:tpAmb"),
        cstat=_texto(elemento, "n:cStat") or "",
        motivo=_texto(elemento, "n:xMotivo"),
        protocolo_xml=etree.tostring(protocolo) if protocolo is not None else None,
        protocolo=_texto(protocolo, "n:infProt/n:nProt") if protocolo is not None else None,
        chave_protocolo=_texto(protocolo, "n:infProt/n:chNF3e") if protocolo is not None else None,
        eventos=tuple(eventos),
        ilegiveis=ilegiveis,
    )


async def consultar(transporte: TransporteSOAP, *, url: str, chave: str, tp_amb: str) -> Situacao:
    """Pergunta a situação ao autorizador; resposta de outro ambiente ou de outra chave é inválida, nunca gravada."""
    resposta = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=montar_cons_sit(chave=chave, tp_amb=tp_amb), servico=SERVICO
    )
    situacao = interpretar(resposta.elemento)
    if situacao.ambiente != tp_amb:
        raise ErroNF3e(f"a consulta da chave {chave} foi respondida por outro ambiente")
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
    "montar_status",
]
