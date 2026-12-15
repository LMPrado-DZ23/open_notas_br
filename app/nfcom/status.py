"""Status do serviço de autorização da NFCom (`NFComStatusServico`, MOC NFCom 1.00a, Visão Geral, §4.4).

Pedido `consStatServNFCom` (tpAmb e xServ "STATUS", §4.4.1), validado no XSD do pacote antes de sair, em XML sem
compactação. Retorno `retConsStatServNFCom` (§4.4.2): `cStat` 107 em operação, 108 e 109 paralisado (§4.4.6), 252
ambiente divergente (J01). Leitura: não autoriza nada. O MOC pede no mínimo 3 minutos entre consultas em laço.
"""

from __future__ import annotations

from dataclasses import dataclass

from lxml import etree

from app.core import servicos_soap
from app.nfcom import NS, VERSAO, xsd
from app.nfe.transporte import ClienteSefaz, TransporteSOAP

SERVICO = servicos_soap.NFCOM_STATUS
CSTAT_EM_OPERACAO = "107"
_NS = {"n": NS}


@dataclass(frozen=True, slots=True)
class StatusServico:
    cstat: str
    motivo: str | None
    ambiente: str | None
    uf: str | None
    recebido_em: str | None
    tempo_medio_s: str | None
    retorno_previsto: str | None
    observacao: str | None

    @property
    def em_operacao(self) -> bool:
        return self.cstat == CSTAT_EM_OPERACAO


def montar(*, tp_amb: str) -> bytes:
    raiz = etree.Element(f"{{{NS}}}consStatServNFCom", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = tp_amb
    etree.SubElement(raiz, f"{{{NS}}}xServ").text = "STATUS"
    xml = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(xml, "consStatServNFCom_v1.00.xsd")
    return xml


def interpretar(raiz: etree._Element) -> StatusServico:
    def campo(tag: str) -> str | None:
        valor = raiz.findtext(f"n:{tag}", namespaces=_NS)
        return valor.strip() if valor and valor.strip() else None

    return StatusServico(
        cstat=campo("cStat") or "",
        motivo=campo("xMotivo"),
        ambiente=campo("tpAmb"),
        uf=campo("cUF"),
        recebido_em=campo("dhRecbto"),
        tempo_medio_s=campo("tMed"),
        retorno_previsto=campo("dhRetorno"),
        observacao=campo("xObs"),
    )


async def consultar(transporte: TransporteSOAP, *, url: str, tp_amb: str) -> StatusServico:
    resposta = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=montar(tp_amb=tp_amb), servico=SERVICO
    )
    return interpretar(resposta.elemento)


__all__ = ["CSTAT_EM_OPERACAO", "SERVICO", "StatusServico", "consultar", "interpretar", "montar"]
