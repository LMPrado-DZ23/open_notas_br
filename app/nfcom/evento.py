"""Eventos do emitente da NFCom: pedido, assinatura, retorno e `procEventoNFCom`.

| `tpEvento` | Evento | `nSeqEvento` | Grupo e XSD | Fonte |
|---|---|---|---|---|
| 110111 | Cancelamento | 1 (L02) | `evCancNFCom_v1.00.xsd` | MOC NFCom 1.00a, Visão Geral §6.1 |
| 110300 | Vinculação do Pagamento | 1 a 999 (L02) | `evVincPgto_v1.00.xsd` | NT NFCom 2026.001 v1.01 §3 |
| 110301 | Cancelamento da Vinculação | 1 a 999 (Q02) | `evCancVincPgto_v1.00.xsd` | NT 2026.001 v1.01 §4 |

Os três têm o emitente como autor ("o emissor do DFe", NT 2026.001 §3 e §4). **Vigência da vinculação**
(cronograma da NT 2026.001 v1.01, p. 3): homologação a partir de 06/04/2026, produção a partir de 04/05/2026; o
evento com `dhEvento` anterior à data do ambiente é recusado sem ir à rede. A NT avisa que o split payment, que dá
uso aos campos, está previsto para 2027.

MOC NFCom 1.00a, Visão Geral:

- §3.6.1: o **único** evento do emitente é o cancelamento (110111); os demais (240140, 240150/240151, 240160 a
  240162, 240170) são do fisco, gerados na autorização de outros documentos;
- §5.1.1: `eventoNFCom` com `infEvento` (`Id` = "ID" + tpEvento + chave + nSeqEvento, 55 posições), cOrgao (UF da
  chave), tpAmb, CNPJ do autor, chNFCom, dhEvento, tpEvento, nSeqEvento e `detEvento` (`versaoEvento`), assinado;
- §6.1: `evCancNFCom` com descEvento "Cancelamento", nProt (16 dígitos) e xJust; regra L02 (rejeição 636): o
  `nSeqEvento` do cancelamento é sempre 1;
- §5.1.7: 135 registra e vincula, 136 registra sem vincular, 134 registra com a NFCom em outra situação; 631 é
  duplicidade (o evento já existe naquela sequência).

O `detEvento` é validado no `evCancNFCom_v1.00.xsd` e o pedido inteiro no `eventoNFCom_v1.00.xsd` (que aceita o
`detEvento` com `processContents="skip"`).
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from lxml import etree

from app.core import servicos_soap
from app.core.fiscal import FUSO_BRASILIA, dh_emi
from app.core.xml_seguro import parser_endurecido
from app.nfcom import NS, VERSAO, ErroNFCom, xsd
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP

SERVICO = servicos_soap.NFCOM_RECEPCAO_EVENTO
TIPO_CANCELAMENTO = "110111"
TIPO_VINCULACAO = "110300"
TIPO_CANCELAMENTO_VINCULACAO = "110301"
SEQUENCIA_CANCELAMENTO = 1
#: NT 2026.001 v1.01, L02 (110300) e Q02 (110301): nSeqEvento de 1 a 999 (rejeição 636).
SEQUENCIA_MAXIMA = 999
#: NT 2026.001 v1.01, cronograma (p. 3): tpAmb 2 (homologação) e 1 (produção).
VIGENCIA_VINCULACAO = {"2": date(2026, 4, 6), "1": date(2026, 5, 4)}
REGRA_VIGENCIA = "NT NFCom 2026.001 v1.01, Histórico de Alterações / Cronograma (p. 3)"
#: MOC NFCom 1.00a §5.1.7: 135 vincula o evento à NFCom; 134 vincula a uma NFCom em situação diferente de
#: autorizada e 136 não vincula (NFCom inexistente). Os três são registro do evento; só o 135 cancela.
CSTAT_REGISTRADO = frozenset({"134", "135", "136"})
CSTAT_VINCULADO = "135"
CSTAT_DUPLICADO = "631"
#: MOC NFCom 1.00a, Visão Geral §3.6.1 (Relação dos Tipos de Evento) e §3.6.2: eventos de marcação do **Fisco**,
#: gerados na autorização (ou no cancelamento) de outro documento que referencia esta NFCom e listados pela consulta.
EVENTOS_DO_FISCO = {
    "240140": "Autorizada NFCom de Substituição",
    "240150": "Autorizada NFCom de Ajuste",
    "240151": "Cancelada NFCom de Ajuste",
    "240160": "Autorizada NFCom de Cofaturamento",
    "240161": "Cancelada NFCom de Cofaturamento",
    "240162": "Substituída NFCom de Cofaturamento",
    "240170": "Liberação Prazo Cancelamento",
}
FISCO_SUBSTITUICAO = "240140"
FISCO_AJUSTE, FISCO_AJUSTE_CANCELADO = "240150", "240151"
FISCO_COFATURAMENTO = "240160"
FISCO_COFATURAMENTO_LIBERADO = frozenset({"240161", "240162"})
MIN_JUSTIFICATIVA = 15
MAX_JUSTIFICATIVA = 255
_NS = {"n": NS}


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


@dataclass(frozen=True, slots=True)
class Pagamento:
    """O `pgto` (`TPagamentoRTC`) do `evVincPgto`: o XSD aceita um por evento."""

    n_pag: str
    id_transacao: str
    tp_meio_pgto: str
    cnpj_receb: str
    cnpj_base_psp: str


def exigir_vigencia(tp_amb: str, momento: datetime) -> None:
    """Recusa a vinculação (ou o cancelamento dela) com `dhEvento` antes da implantação no ambiente."""
    inicio = VIGENCIA_VINCULACAO[tp_amb]
    dia = momento.astimezone(FUSO_BRASILIA).date()
    if dia < inicio:
        raise ErroNFCom(
            f"evento de vinculação de pagamento em {dia:%d/%m/%Y}: implantado em {inicio:%d/%m/%Y} no tpAmb "
            f"{tp_amb}",
            regra=REGRA_VIGENCIA,
        )


def _montar(
    *,
    tipo: str,
    sequencia: int,
    chave: str,
    cnpj: str,
    tp_amb: str,
    momento: datetime,
    grupo: Callable[[etree._Element], etree._Element],
    xsd_grupo: str,
) -> bytes:
    """`eventoNFCom` sem assinatura (`Id` = "ID" + tpEvento + chave + nSeqEvento de 3); o grupo do tipo já
    conferido no XSD dele (o `detEvento` do envelope é `processContents="skip"`)."""
    raiz = etree.Element(f"{{{NS}}}eventoNFCom", nsmap={None: NS}, versao=VERSAO)
    inf = etree.SubElement(raiz, f"{{{NS}}}infEvento")
    inf.set("Id", f"ID{tipo}{chave}{sequencia:03d}")
    for tag, valor in (
        ("cOrgao", chave[:2]),
        ("tpAmb", tp_amb),
        ("CNPJ", cnpj),
        ("chNFCom", chave),
        ("dhEvento", dh_emi(momento)),
        ("tpEvento", tipo),
        ("nSeqEvento", str(sequencia)),
    ):
        etree.SubElement(inf, f"{{{NS}}}{tag}").text = valor
    det = etree.SubElement(inf, f"{{{NS}}}detEvento", versaoEvento=VERSAO)
    xsd.validar(etree.tostring(grupo(det)), xsd_grupo)
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def _sub(pai: etree._Element, tag: str, texto: str | None = None) -> etree._Element:
    elemento = etree.SubElement(pai, f"{{{NS}}}{tag}")
    if texto is not None:
        elemento.text = texto
    return elemento


def montar_cancelamento(
    *, chave: str, cnpj: str, protocolo: str, justificativa: str, tp_amb: str, momento: datetime
) -> bytes:
    """Pedido de cancelamento sem assinatura; o `detEvento` já conferido no XSD do evento específico."""

    def grupo(det: etree._Element) -> etree._Element:
        cancelamento = _sub(det, "evCancNFCom")
        _sub(cancelamento, "descEvento", "Cancelamento")
        _sub(cancelamento, "nProt", protocolo)
        _sub(cancelamento, "xJust", justificativa)
        return cancelamento

    return _montar(
        tipo=TIPO_CANCELAMENTO,
        sequencia=SEQUENCIA_CANCELAMENTO,
        chave=chave,
        cnpj=cnpj,
        tp_amb=tp_amb,
        momento=momento,
        grupo=grupo,
        xsd_grupo="evCancNFCom_v1.00.xsd",
    )


def montar_vinculacao(
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    pagamento: Pagamento,
    sequencia: int,
    tp_amb: str,
    momento: datetime,
) -> bytes:
    """110300 (NT 2026.001 v1.01 §3): `evVincPgto` com o protocolo da NFCom e um `pgto`."""
    exigir_vigencia(tp_amb, momento)

    def grupo(det: etree._Element) -> etree._Element:
        vinculacao = _sub(det, "evVincPgto")
        _sub(vinculacao, "descEvento", "Vinculação do Pagamento")
        _sub(vinculacao, "nProt", protocolo)
        pgto = _sub(vinculacao, "pgto")
        pgto.set("nPag", pagamento.n_pag)
        pgto.set("idTransacao", pagamento.id_transacao)
        _sub(pgto, "tpMeioPgto", pagamento.tp_meio_pgto)
        _sub(pgto, "CNPJReceb", pagamento.cnpj_receb)
        _sub(pgto, "CNPJBasePSP", pagamento.cnpj_base_psp)
        return vinculacao

    return _montar(
        tipo=TIPO_VINCULACAO,
        sequencia=sequencia,
        chave=chave,
        cnpj=cnpj,
        tp_amb=tp_amb,
        momento=momento,
        grupo=grupo,
        xsd_grupo="evVincPgto_v1.00.xsd",
    )


def montar_cancelamento_vinculacao(
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    protocolo_vinculacao: str,
    sequencia: int,
    tp_amb: str,
    momento: datetime,
) -> bytes:
    """110301 (NT 2026.001 v1.01 §4): `evCancVincPgto` com o protocolo da NFCom e o da vinculação (Q05)."""
    exigir_vigencia(tp_amb, momento)

    def grupo(det: etree._Element) -> etree._Element:
        cancelamento = _sub(det, "evCancVincPgto")
        _sub(cancelamento, "descEvento", "Cancelamento da vinculação do pagamento")
        _sub(cancelamento, "nProt", protocolo)
        _sub(cancelamento, "nProtVincPgto", protocolo_vinculacao)
        return cancelamento

    return _montar(
        tipo=TIPO_CANCELAMENTO_VINCULACAO,
        sequencia=sequencia,
        chave=chave,
        cnpj=cnpj,
        tp_amb=tp_amb,
        momento=momento,
        grupo=grupo,
        xsd_grupo="evCancVincPgto_v1.00.xsd",
    )


def assinar(xml: bytes, certificado) -> bytes:
    """Assinatura do leiaute (MOC §3.2.4) sobre `infEvento`, validada no `eventoNFCom_v1.00.xsd`."""
    from app.nfe.assinatura import assinar_nfe

    assinado = assinar_nfe(xml, certificado)
    xsd.validar(assinado, "eventoNFCom_v1.00.xsd")
    return assinado


def interpretar_retorno(raiz: etree._Element) -> ResultadoEvento:
    def campo(tag: str) -> str | None:
        valor = raiz.findtext(f"n:infEvento/n:{tag}", namespaces=_NS)
        return valor.strip() if valor and valor.strip() else None

    return ResultadoEvento(
        cstat=campo("cStat") or "",
        motivo=campo("xMotivo"),
        ambiente=campo("tpAmb"),
        chave=campo("chNFCom"),
        tipo=campo("tpEvento"),
        sequencia=campo("nSeqEvento"),
        protocolo=campo("nProt"),
        registro=campo("dhRegEvento"),
    )


def montar_proc(evento_assinado: bytes, retorno: etree._Element) -> bytes:
    """`procEventoNFCom` = evento assinado + `retEventoNFCom`, validado no XSD."""
    raiz = etree.Element(f"{{{NS}}}procEventoNFCom", nsmap={None: NS}, versao=VERSAO)
    raiz.append(etree.fromstring(evento_assinado, parser_endurecido()))
    raiz.append(copy.deepcopy(retorno))
    proc = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(proc, "procEventoNFCom_v1.00.xsd")
    return proc


async def enviar(transporte: TransporteSOAP, *, url: str, evento_assinado: bytes) -> RespostaSefaz:
    """Evento em XML puro (§3.4.1), sem compactação."""
    return await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=evento_assinado, servico=SERVICO
    )


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_REGISTRADO",
    "CSTAT_VINCULADO",
    "EVENTOS_DO_FISCO",
    "FISCO_AJUSTE",
    "FISCO_AJUSTE_CANCELADO",
    "FISCO_COFATURAMENTO",
    "FISCO_COFATURAMENTO_LIBERADO",
    "FISCO_SUBSTITUICAO",
    "MAX_JUSTIFICATIVA",
    "MIN_JUSTIFICATIVA",
    "SEQUENCIA_MAXIMA",
    "SERVICO",
    "TIPO_CANCELAMENTO",
    "TIPO_CANCELAMENTO_VINCULACAO",
    "TIPO_VINCULACAO",
    "VIGENCIA_VINCULACAO",
    "Pagamento",
    "ResultadoEvento",
    "assinar",
    "enviar",
    "exigir_vigencia",
    "interpretar_retorno",
    "montar_cancelamento",
    "montar_cancelamento_vinculacao",
    "montar_proc",
    "montar_vinculacao",
]
