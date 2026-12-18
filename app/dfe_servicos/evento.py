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
#: Eventos de marcação do **Fisco** (§3.6.1, "Relação dos Tipos de Evento", e §3.6.2 dos três MOC), gerados na
#: autorização (ou no cancelamento) de outro documento que referencia este e listados pela consulta. Os códigos são
#: os mesmos nos três; o ajuste (240150/240151) só existe na NFCom. O que cada documento tem fica no perfil.
FISCO_SUBSTITUICAO = "240140"
FISCO_AJUSTE, FISCO_AJUSTE_CANCELADO = "240150", "240151"
FISCO_CONJUNTO = "240160"
FISCO_CONJUNTO_LIBERADO = frozenset({"240161", "240162"})
FISCO_LIBERACAO_PRAZO = "240170"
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


#: Vinculação de pagamento (NT 2026.001 v1.01 §3) e o cancelamento dela (§4), do emitente; sequência 1 a 999 (L02 e
#: Q02). Na NFAg e na NFGás; a NFCom os tem em outro lote.
TIPO_VINCULACAO = "110300"
TIPO_CANCELAMENTO_VINCULACAO = "110301"
SEQUENCIA_MAXIMA = 999
#: `pgto/@nPag` do `TPagamentoRTC` (DFeTiposBasicos_v1.00.xsd dos três pacotes): 1 a 990; a NT 2026.001 v1.01 §3
#: o dá como N de tamanho 3.
NPAG_MAXIMO = 990
#: Os textos do `TPagamentoRTC` (mesmo arquivo): `idTransacao` (`TStringRTC`, 2 a 35), `tpMeioPgto` e `CNPJBasePSP`
#: (`TCnpjBaseRTC`). O v1 os põe no esquema do pedido; o v2 recebe `dados` livres e confere antes de gravar.
CAMPOS_DO_PAGAMENTO = {
    "idTransacao": r"^(?=.{2,35}$)[!-ÿ]([ -ÿ]*[!-ÿ])?$",
    "tpMeioPgto": r"^[0-9]{2}$",
    "CNPJBasePSP": r"^[A-Z0-9]{8}$",
}


@dataclass(frozen=True, slots=True)
class Pagamento:
    """Um `pgto` do `TPagamentoRTC`: numerador, identificador da transação e quem recebe."""

    nPag: int
    idTransacao: str
    tpMeioPgto: str
    CNPJReceb: str
    CNPJBasePSP: str


def _evento(
    perfil: Perfil,
    *,
    chave: str,
    cnpj: str,
    tipo: str,
    sequencia: int,
    tp_amb: str,
    momento: datetime,
) -> tuple[etree._Element, etree._Element]:
    """`evento*` com o `infEvento` genérico (§5.1.1) e o `detEvento` vazio, para o específico entrar."""
    ns = perfil.ns
    raiz = etree.Element(f"{{{ns}}}{perfil.evento_raiz}", nsmap={None: ns}, versao=perfil.versao)
    inf = etree.SubElement(raiz, f"{{{ns}}}infEvento")
    inf.set("Id", f"ID{tipo}{chave}{sequencia:03d}")
    for tag, valor in (
        ("cOrgao", chave[:2]),
        ("tpAmb", tp_amb),
        ("CNPJ", cnpj),
        (perfil.ch, chave),
        ("dhEvento", dh_emi(momento)),
        ("tpEvento", tipo),
        ("nSeqEvento", str(sequencia)),
    ):
        etree.SubElement(inf, f"{{{ns}}}{tag}").text = valor
    det = etree.SubElement(inf, f"{{{ns}}}detEvento", versaoEvento=perfil.versao)
    return raiz, det


def montar_vinculacao(
    perfil: Perfil,
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    pagamentos: list[Pagamento],
    sequencia: int,
    tp_amb: str,
    momento: datetime,
) -> bytes:
    """Evento 110300 (`evVincPgto`): o protocolo do documento e os pagamentos vinculados (NT 2026.001 §3)."""
    ns = perfil.ns
    raiz, det = _evento(
        perfil,
        chave=chave,
        cnpj=cnpj,
        tipo=TIPO_VINCULACAO,
        sequencia=sequencia,
        tp_amb=tp_amb,
        momento=momento,
    )
    grupo = etree.SubElement(det, f"{{{ns}}}evVincPgto")
    etree.SubElement(grupo, f"{{{ns}}}descEvento").text = "Vinculação do Pagamento"
    etree.SubElement(grupo, f"{{{ns}}}nProt").text = protocolo
    for pagamento in pagamentos:
        pgto = etree.SubElement(
            grupo, f"{{{ns}}}pgto", nPag=str(pagamento.nPag), idTransacao=pagamento.idTransacao
        )
        etree.SubElement(pgto, f"{{{ns}}}tpMeioPgto").text = pagamento.tpMeioPgto
        etree.SubElement(pgto, f"{{{ns}}}CNPJReceb").text = pagamento.CNPJReceb
        etree.SubElement(pgto, f"{{{ns}}}CNPJBasePSP").text = pagamento.CNPJBasePSP
    xsd.validar(perfil, etree.tostring(grupo), "evVincPgto_v1.00.xsd")
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def montar_cancelamento_vinculacao(
    perfil: Perfil,
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    protocolo_vinculacao: str,
    sequencia: int,
    tp_amb: str,
    momento: datetime,
) -> bytes:
    """Evento 110301 (`evCancVincPgto`): o protocolo do documento e o do evento de vinculação (NT 2026.001 §4)."""
    ns = perfil.ns
    raiz, det = _evento(
        perfil,
        chave=chave,
        cnpj=cnpj,
        tipo=TIPO_CANCELAMENTO_VINCULACAO,
        sequencia=sequencia,
        tp_amb=tp_amb,
        momento=momento,
    )
    grupo = etree.SubElement(det, f"{{{ns}}}evCancVincPgto")
    etree.SubElement(grupo, f"{{{ns}}}descEvento").text = "Cancelamento da vinculação do pagamento"
    etree.SubElement(grupo, f"{{{ns}}}nProt").text = protocolo
    etree.SubElement(grupo, f"{{{ns}}}nProtVincPgto").text = protocolo_vinculacao
    xsd.validar(perfil, etree.tostring(grupo), "evCancVincPgto_v1.00.xsd")
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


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
    "CAMPOS_DO_PAGAMENTO",
    "CSTAT_DUPLICADO",
    "CSTAT_REGISTRADO",
    "CSTAT_VINCULADO",
    "FISCO_AJUSTE",
    "FISCO_AJUSTE_CANCELADO",
    "FISCO_CONJUNTO",
    "FISCO_CONJUNTO_LIBERADO",
    "FISCO_LIBERACAO_PRAZO",
    "FISCO_SUBSTITUICAO",
    "MAX_JUSTIFICATIVA",
    "MIN_JUSTIFICATIVA",
    "NPAG_MAXIMO",
    "SEQUENCIA_CANCELAMENTO",
    "SEQUENCIA_MAXIMA",
    "TIPO_CANCELAMENTO",
    "TIPO_CANCELAMENTO_VINCULACAO",
    "TIPO_VINCULACAO",
    "Pagamento",
    "ResultadoEvento",
    "assinar",
    "enviar",
    "interpretar_retorno",
    "montar_cancelamento",
    "montar_cancelamento_vinculacao",
    "montar_proc",
    "montar_vinculacao",
]
