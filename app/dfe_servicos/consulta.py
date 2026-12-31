"""Consulta da situação (`*Consulta`, Visão Geral §4.3) e status do serviço (`*StatusServico`, §4.4).

Consulta: pedido `consSit*` (tpAmb, xServ "CONSULTAR", chave), validado no XSD antes de sair. Retorno `retConsSit*`:
`cStat` da situação (100 autorizada, 101 cancelada, 102 substituída, 150 autorizada fora de prazo; 217 não consta),
o `prot*` e os eventos com protocolo (`procEvento*`, 0-N) — inclusive os de marcação do fisco.

Status: pedido `consStatServ*` (tpAmb, xServ "STATUS"); retorno `retConsStatServ*` com `cStat` 107 ("Serviço em
operação"), 108 (paralisado momentaneamente) ou 109 (paralisado sem previsão), `cUF`, e `tMed`, `dhRetorno` e
`xObs` opcionais.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from lxml import etree

from app.dfe_servicos import Perfil, xsd
from app.dfe_servicos.autorizacao import Resultado, interpretar_retorno
from app.nfe.transporte import ClienteSefaz, ErroTransporte, RespostaSefaz, TransporteSOAP

#: Situação cancelada ("101 - Cancelamento homologado").
CSTAT_CANCELADA = "101"
CSTAT_NAO_CONSTA = "217"
#: Status: "107 - Serviço em operação".
CSTAT_EM_OPERACAO = "107"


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
    autorizacao: Resultado
    eventos: tuple[EventoConsultado, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class Status:
    cstat: str
    motivo: str | None
    ambiente: str | None
    tempo_medio: str | None
    retorno_previsto: str | None
    momento: str | None
    #: `cUF` e `xObs` do retorno (§4.4.2).
    uf: str | None = None
    observacao: str | None = None

    @property
    def em_operacao(self) -> bool:
        return self.cstat == CSTAT_EM_OPERACAO


def montar(perfil: Perfil, *, chave: str, tp_amb: str) -> bytes:
    ns = perfil.ns
    raiz = etree.Element(f"{{{ns}}}{perfil.cons_sit}", nsmap={None: ns}, versao=perfil.versao)
    etree.SubElement(raiz, f"{{{ns}}}tpAmb").text = tp_amb
    etree.SubElement(raiz, f"{{{ns}}}xServ").text = "CONSULTAR"
    etree.SubElement(raiz, f"{{{ns}}}{perfil.ch}").text = chave
    xml = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(perfil, xml, perfil.xsd(perfil.cons_sit))
    return xml


def _sequencia(texto: str | None) -> int:
    """`nSeqEvento` do evento listado; fora do `TNSeqEvento` (o retorno não passa pelo XSD) vira 0, que nenhum
    evento usa: o evento não é tomado por nenhum outro."""
    valor = (texto or "").strip()
    return int(valor) if re.fullmatch(r"[0-9]{1,3}", valor) else 0


def _processados(perfil: Perfil, raiz: etree._Element) -> Iterator[etree._Element]:
    """Os eventos processados do retorno. No XSD (`consSit*TiposBasico_v1.00.xsd`), o `procEvento*` da consulta é um
    invólucro com um `xs:any`: "Retornar procEvento* da versão correspondente". O processado vem dentro dele; a forma
    sem o invólucro também é lida. A prova é conferida do mesmo jeito nas duas (`servico.prova_listada`)."""
    for item in raiz.iterfind(f"{{{perfil.ns}}}{perfil.proc_evento}"):
        dentro = item.findall(f"{{{perfil.ns}}}{perfil.proc_evento}")
        yield from dentro or [item]


def interpretar(perfil: Perfil, raiz: etree._Element) -> Situacao:
    ns = {"n": perfil.ns}
    pedido = f"n:{perfil.evento_raiz}/n:infEvento"
    retorno = f"n:{perfil.ret_evento}/n:infEvento"
    eventos = [
        EventoConsultado(
            tipo=(proc.findtext(f"{pedido}/n:tpEvento", namespaces=ns) or "").strip(),
            sequencia=_sequencia(proc.findtext(f"{pedido}/n:nSeqEvento", namespaces=ns)),
            cstat=(proc.findtext(f"{retorno}/n:cStat", namespaces=ns) or "").strip(),
            protocolo=(proc.findtext(f"{retorno}/n:nProt", namespaces=ns) or "").strip() or None,
            # Documento à parte: o que vier solto depois do evento não é dele.
            xml=etree.tostring(proc, with_tail=False),
        )
        for proc in _processados(perfil, raiz)
    ]
    return Situacao(
        cstat=(raiz.findtext("n:cStat", namespaces=ns) or "").strip(),
        motivo=(raiz.findtext("n:xMotivo", namespaces=ns) or "").strip() or None,
        autorizacao=interpretar_retorno(perfil, raiz),
        eventos=tuple(eventos),
    )


async def consultar(
    perfil: Perfil, transporte: TransporteSOAP, *, url: str, chave: str, tp_amb: str
) -> Situacao:
    resposta: RespostaSefaz = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=montar(perfil, chave=chave, tp_amb=tp_amb), servico=perfil.consulta
    )
    if resposta.elemento.findtext(f"{{{perfil.ns}}}tpAmb") != tp_amb:
        raise ErroTransporte("a consulta foi respondida por outro ambiente; nada foi gravado")
    return interpretar(perfil, resposta.elemento)


def montar_status(perfil: Perfil, *, tp_amb: str) -> bytes:
    ns = perfil.ns
    raiz = etree.Element(f"{{{ns}}}{perfil.cons_stat}", nsmap={None: ns}, versao=perfil.versao)
    etree.SubElement(raiz, f"{{{ns}}}tpAmb").text = tp_amb
    etree.SubElement(raiz, f"{{{ns}}}xServ").text = "STATUS"
    xml = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(perfil, xml, perfil.xsd(perfil.cons_stat))
    return xml


def interpretar_status(perfil: Perfil, raiz: etree._Element) -> Status:
    ns = {"n": perfil.ns}

    def campo(tag: str) -> str | None:
        valor = raiz.findtext(f"n:{tag}", namespaces=ns)
        return valor.strip() if valor and valor.strip() else None

    return Status(
        cstat=campo("cStat") or "",
        motivo=campo("xMotivo"),
        ambiente=campo("tpAmb"),
        tempo_medio=campo("tMed"),
        retorno_previsto=campo("dhRetorno"),
        momento=campo("dhRecbto"),
        uf=campo("cUF"),
        observacao=campo("xObs"),
    )


async def consultar_status(
    perfil: Perfil, transporte: TransporteSOAP, *, url: str, tp_amb: str
) -> Status:
    assert perfil.status is not None  # só documento com o serviço de status chega aqui
    resposta = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=montar_status(perfil, tp_amb=tp_amb), servico=perfil.status
    )
    return interpretar_status(perfil, resposta.elemento)


__all__ = [
    "CSTAT_CANCELADA",
    "CSTAT_EM_OPERACAO",
    "CSTAT_NAO_CONSTA",
    "EventoConsultado",
    "Situacao",
    "Status",
    "consultar",
    "consultar_status",
    "interpretar",
    "interpretar_status",
    "montar",
    "montar_status",
]
