"""Evento de cancelamento da NF3e (110111): XML, assinatura, validação, envio e leitura do retorno.

Fontes: MOC NF3e 1.00a, Visão Geral §5 (FP01 a FP15 e FR01 a FR16; regras K01 a K16) e §6.1 (GP01 a GP04;
regras L01 a L11); XSD `eventoNF3e_v1.00.xsd`, `evCancNF3e_v1.00.xsd`, `retEventoNF3e_v1.00.xsd` e
`procEventoNF3e_v1.00.xsd`.

- `Id` = "ID" + `tpEvento` + chave + `nSeqEvento` com 2 posições (FP04; K04, 628);
- `nSeqEvento` do cancelamento é 1 (L02, 636);
- `detEvento` é `xs:any` com `processContents="skip"` no XSD do envelope: o `evCancNF3e` é validado no XSD
  próprio (K06, 630) antes de assinar;
- 135 (vinculado), 134 (vinculado a NF3e em outra situação) e 136 (vinculação prejudicada) registram o evento;
  631 é duplicidade (K09) — o evento já existe no autorizador, sem prova nesta resposta.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from lxml import etree

from app.certificates.cofre import CertificadoA1
from app.core import servicos_soap
from app.nf3e import (
    NS,
    SCHEMA_EV_CANC,
    SCHEMA_EVENTO,
    SCHEMA_PROC_EVENTO,
    SCHEMA_RET_EVENTO,
    VERSAO,
    ler_xml,
    validar_no_schema,
)
from app.nfe.assinatura import assinar_nfe
from app.nfe.transporte import ClienteSefaz, TransporteSOAP

SERVICO = servicos_soap.NF3E_RECEPCAO_EVENTO
TIPO_CANCELAMENTO = "110111"
SEQUENCIA_CANCELAMENTO = 1
CSTAT_REGISTRADO = frozenset({"135", "134", "136"})
CSTAT_DUPLICADO = "631"


@dataclass(frozen=True, slots=True)
class RetornoEvento:
    cstat: str
    motivo: str | None
    protocolo: str | None
    dh_registro: str | None
    retorno_xml: bytes

    @property
    def registrado(self) -> bool:
        return self.cstat in CSTAT_REGISTRADO and self.protocolo is not None


def montar_cancelamento(
    *,
    chave: str,
    cnpj: str,
    tp_amb: str,
    protocolo: str,
    justificativa: str,
    dh_evento: datetime,
    certificado: CertificadoA1,
) -> bytes:
    """`eventoNF3e` de cancelamento assinado, validado no XSD do envelope e no do `evCancNF3e`."""
    raiz = etree.Element(f"{{{NS}}}eventoNF3e", nsmap={None: NS})
    raiz.set("versao", VERSAO)
    inf = etree.SubElement(raiz, f"{{{NS}}}infEvento")
    inf.set("Id", f"ID{TIPO_CANCELAMENTO}{chave}{SEQUENCIA_CANCELAMENTO:02d}")
    for tag, valor in (
        ("cOrgao", chave[:2]),
        ("tpAmb", tp_amb),
        ("CNPJ", cnpj),
        ("chNF3e", chave),
        ("dhEvento", dh_evento.isoformat(timespec="seconds")),
        ("tpEvento", TIPO_CANCELAMENTO),
        ("nSeqEvento", str(SEQUENCIA_CANCELAMENTO)),
    ):
        etree.SubElement(inf, f"{{{NS}}}{tag}").text = valor
    det = etree.SubElement(inf, f"{{{NS}}}detEvento")
    det.set("versaoEvento", VERSAO)
    canc = etree.SubElement(det, f"{{{NS}}}evCancNF3e")
    etree.SubElement(canc, f"{{{NS}}}descEvento").text = "Cancelamento"
    etree.SubElement(canc, f"{{{NS}}}nProt").text = protocolo
    etree.SubElement(canc, f"{{{NS}}}xJust").text = justificativa
    # O XSD do evento declara `evCancNF3e` como elemento raiz: valida-se o grupo como documento próprio.
    validar_no_schema(ler_xml(etree.tostring(canc)), SCHEMA_EV_CANC, rotulo="evCancNF3e")
    assinado = assinar_nfe(etree.tostring(raiz), certificado)
    validar_no_schema(ler_xml(assinado), SCHEMA_EVENTO, rotulo="eventoNF3e")
    return assinado


def interpretar(elemento: etree._Element) -> RetornoEvento:
    """Lê o `retEventoNF3e`, validado no XSD ao chegar."""
    validar_no_schema(elemento, SCHEMA_RET_EVENTO, rotulo="retEventoNF3e")

    def campo(tag: str) -> str | None:
        return (elemento.findtext(f"{{{NS}}}infEvento/{{{NS}}}{tag}") or "").strip() or None

    return RetornoEvento(
        cstat=campo("cStat") or "",
        motivo=campo("xMotivo"),
        protocolo=campo("nProt"),
        dh_registro=campo("dhRegEvento"),
        retorno_xml=etree.tostring(elemento),
    )


async def enviar(transporte: TransporteSOAP, *, url: str, evento_assinado: bytes) -> etree._Element:
    """Envia o evento assinado e devolve o `retEventoNF3e` desenvelopado (ainda não interpretado)."""
    resposta = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=evento_assinado, servico=SERVICO
    )
    return resposta.elemento


def montar_proc(evento_assinado: bytes, retorno: bytes) -> bytes:
    """`procEventoNF3e` = evento assinado + `retEventoNF3e`, validado no XSD oficial."""
    raiz = etree.Element(f"{{{NS}}}procEventoNF3e", nsmap={None: NS})
    raiz.set("versao", VERSAO)
    raiz.append(ler_xml(evento_assinado))
    raiz.append(ler_xml(retorno))
    validar_no_schema(raiz, SCHEMA_PROC_EVENTO, rotulo="procEventoNF3e")
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_REGISTRADO",
    "SEQUENCIA_CANCELAMENTO",
    "SERVICO",
    "TIPO_CANCELAMENTO",
    "RetornoEvento",
    "enviar",
    "interpretar",
    "montar_cancelamento",
    "montar_proc",
]
