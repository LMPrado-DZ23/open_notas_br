"""Evento de cancelamento (110111): pedido, assinatura, retorno e `procEvento*`.

Visão Geral dos três MOC:

- §3.6.1: o **único** evento do emitente é o cancelamento (110111); os demais são do fisco, gerados na autorização
  de outros documentos;
- §5.1.1: `evento*` com `infEvento` (`Id` = "ID" + tpEvento + chave + nSeqEvento, 55 posições), cOrgao (UF da
  chave), tpAmb, CNPJ do autor, chave, dhEvento, tpEvento, nSeqEvento e `detEvento` (`versaoEvento`), assinado;
- §6.1: `evCanc*` com descEvento "Cancelamento", nProt (16 dígitos) e xJust; regra L02: o `nSeqEvento` do
  cancelamento é sempre 1;
- §5.1.7: 135 registra e vincula, 136 registra sem vincular, 134 registra com o documento em outra situação; 631 é
  duplicidade (o evento já existe naquela sequência).

O `detEvento` é validado no `evCanc*_v1.00.xsd` e o pedido inteiro no `evento*_v1.00.xsd` (que aceita o
`detEvento` com `processContents="skip"`).
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from datetime import datetime

from lxml import etree

from app.core.fiscal import dh_emi
from app.core.xml_seguro import parser_endurecido
from app.dfe_servicos import Perfil, xsd
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP

TIPO_CANCELAMENTO = "110111"
SEQUENCIA_CANCELAMENTO = 1
#: §5.1.7: 135 vincula o evento ao documento; 134 vincula a um documento em situação diferente de autorizado e
#: 136 não vincula (documento inexistente). Os três são registro do evento; só o 135 cancela.
CSTAT_REGISTRADO = frozenset({"134", "135", "136"})
CSTAT_VINCULADO = "135"
CSTAT_DUPLICADO = "631"
MIN_JUSTIFICATIVA = 15
MAX_JUSTIFICATIVA = 255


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
    perfil: Perfil,
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    justificativa: str,
    tp_amb: str,
    momento: datetime,
) -> bytes:
    """Pedido de cancelamento sem assinatura; o `detEvento` já conferido no XSD do evento específico."""
    ns = perfil.ns
    raiz = etree.Element(f"{{{ns}}}{perfil.evento_raiz}", nsmap={None: ns}, versao=perfil.versao)
    inf = etree.SubElement(raiz, f"{{{ns}}}infEvento")
    inf.set("Id", f"ID{TIPO_CANCELAMENTO}{chave}{SEQUENCIA_CANCELAMENTO:03d}")
    for tag, valor in (
        ("cOrgao", chave[:2]),
        ("tpAmb", tp_amb),
        ("CNPJ", cnpj),
        (perfil.ch, chave),
        ("dhEvento", dh_emi(momento)),
        ("tpEvento", TIPO_CANCELAMENTO),
        ("nSeqEvento", str(SEQUENCIA_CANCELAMENTO)),
    ):
        etree.SubElement(inf, f"{{{ns}}}{tag}").text = valor
    det = etree.SubElement(inf, f"{{{ns}}}detEvento", versaoEvento=perfil.versao)
    cancelamento = etree.SubElement(det, f"{{{ns}}}{perfil.ev_canc}")
    etree.SubElement(cancelamento, f"{{{ns}}}descEvento").text = "Cancelamento"
    etree.SubElement(cancelamento, f"{{{ns}}}nProt").text = protocolo
    etree.SubElement(cancelamento, f"{{{ns}}}xJust").text = justificativa
    xsd.validar(perfil, etree.tostring(cancelamento), perfil.xsd(perfil.ev_canc))
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def assinar(perfil: Perfil, xml: bytes, certificado) -> bytes:
    """Assinatura do leiaute (§3.2.4) sobre `infEvento`, validada no `evento*_v1.00.xsd`."""
    from app.nfe.assinatura import assinar_nfe

    assinado = assinar_nfe(xml, certificado)
    xsd.validar(perfil, assinado, perfil.xsd(perfil.evento_raiz))
    return assinado


def interpretar_retorno(perfil: Perfil, raiz: etree._Element) -> ResultadoEvento:
    ns = {"n": perfil.ns}

    def campo(tag: str) -> str | None:
        valor = raiz.findtext(f"n:infEvento/n:{tag}", namespaces=ns)
        return valor.strip() if valor and valor.strip() else None

    return ResultadoEvento(
        cstat=campo("cStat") or "",
        motivo=campo("xMotivo"),
        ambiente=campo("tpAmb"),
        chave=campo(perfil.ch),
        tipo=campo("tpEvento"),
        sequencia=campo("nSeqEvento"),
        protocolo=campo("nProt"),
        registro=campo("dhRegEvento"),
    )


def montar_proc(perfil: Perfil, evento_assinado: bytes, retorno: etree._Element) -> bytes:
    """`procEvento*` = evento assinado + `retEvento*`, validado no XSD."""
    ns = perfil.ns
    raiz = etree.Element(f"{{{ns}}}{perfil.proc_evento}", nsmap={None: ns}, versao=perfil.versao)
    raiz.append(etree.fromstring(evento_assinado, parser_endurecido()))
    raiz.append(copy.deepcopy(retorno))
    proc = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(perfil, proc, perfil.xsd(perfil.proc_evento))
    return proc


async def enviar(
    perfil: Perfil, transporte: TransporteSOAP, *, url: str, evento_assinado: bytes
) -> RespostaSefaz:
    """Evento em XML puro (§3.4.1), sem compactação."""
    return await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=evento_assinado, servico=perfil.evento
    )


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_REGISTRADO",
    "CSTAT_VINCULADO",
    "MAX_JUSTIFICATIVA",
    "MIN_JUSTIFICATIVA",
    "SEQUENCIA_CANCELAMENTO",
    "TIPO_CANCELAMENTO",
    "ResultadoEvento",
    "assinar",
    "enviar",
    "interpretar_retorno",
    "montar_cancelamento",
    "montar_proc",
]
