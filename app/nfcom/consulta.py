"""Consulta da situação da NFCom (`NFComConsulta`, MOC NFCom 1.00a, Visão Geral, §4.3), pelo núcleo comum.

Pedido `consSitNFCom` (tpAmb, xServ "CONSULTAR", chNFCom), validado no XSD antes de sair. Retorno `retConsSitNFCom`:
`cStat` da situação (§4.3.6: 100 autorizada, 101 cancelada, 102 substituída, 150 autorizada fora de prazo; 217 não
consta), o `protNFCom` e os eventos com protocolo (`procEventoNFCom`, 0-N) — inclusive os de marcação do fisco
(§3.6.2).
"""

from __future__ import annotations

from lxml import etree

from app.core import servicos_soap
from app.dfe_servicos import consulta as _nucleo
from app.dfe_servicos.consulta import (
    CSTAT_CANCELADA,
    CSTAT_NAO_CONSTA,
    EventoConsultado,
    Situacao,
)
from app.nfcom.perfil import PERFIL
from app.nfe.transporte import TransporteSOAP

SERVICO = servicos_soap.NFCOM_CONSULTA


def montar(*, chave: str, tp_amb: str) -> bytes:
    return _nucleo.montar(PERFIL, chave=chave, tp_amb=tp_amb)


def interpretar(raiz: etree._Element) -> Situacao:
    return _nucleo.interpretar(PERFIL, raiz)


async def consultar(transporte: TransporteSOAP, *, url: str, chave: str, tp_amb: str) -> Situacao:
    return await _nucleo.consultar(PERFIL, transporte, url=url, chave=chave, tp_amb=tp_amb)


__all__ = [
    "CSTAT_CANCELADA",
    "CSTAT_NAO_CONSTA",
    "SERVICO",
    "EventoConsultado",
    "Situacao",
    "consultar",
    "interpretar",
    "montar",
]
