"""Evento de cancelamento da NFCom (110111), pelo núcleo comum (`app.dfe_servicos.evento`).

MOC NFCom 1.00a, Visão Geral: §3.6.1 (o **único** evento do emitente é o cancelamento), §5.1.1 (`eventoNFCom`),
§6.1 (`evCancNFCom`; regra L02, rejeição 636: `nSeqEvento` sempre 1) e §5.1.7 (135 registra e vincula, 136 sem
vincular, 134 com a NFCom em outra situação; 631 duplicidade).
"""

from __future__ import annotations

from datetime import datetime

from lxml import etree

from app.core import servicos_soap
from app.dfe_servicos import evento as _nucleo
from app.dfe_servicos.evento import (
    CSTAT_DUPLICADO,
    CSTAT_REGISTRADO,
    CSTAT_VINCULADO,
    MAX_JUSTIFICATIVA,
    MIN_JUSTIFICATIVA,
    SEQUENCIA_CANCELAMENTO,
    SEQUENCIA_MAXIMA,
    TIPO_CANCELAMENTO,
    TIPO_CANCELAMENTO_VINCULACAO,
    TIPO_VINCULACAO,
    ResultadoEvento,
)
from app.nfcom.perfil import PERFIL
from app.nfe.transporte import RespostaSefaz, TransporteSOAP

SERVICO = servicos_soap.NFCOM_RECEPCAO_EVENTO
#: MOC NFCom 1.00a §3.6.1 e §3.6.2: eventos de marcação do Fisco (código e descrição), do perfil.
EVENTOS_DO_FISCO = dict(PERFIL.eventos_fisco)


def montar_cancelamento(
    *, chave: str, cnpj: str, protocolo: str, justificativa: str, tp_amb: str, momento: datetime
) -> bytes:
    """Pedido de cancelamento sem assinatura; o `detEvento` já conferido no XSD do evento específico."""
    return _nucleo.montar_cancelamento(
        PERFIL,
        chave=chave,
        cnpj=cnpj,
        protocolo=protocolo,
        justificativa=justificativa,
        tp_amb=tp_amb,
        momento=momento,
    )


def assinar(xml: bytes, certificado) -> bytes:
    return _nucleo.assinar(PERFIL, xml, certificado)


def interpretar_retorno(raiz: etree._Element) -> ResultadoEvento:
    return _nucleo.interpretar_retorno(PERFIL, raiz)


def montar_proc(evento_assinado: bytes, retorno: etree._Element) -> bytes:
    return _nucleo.montar_proc(PERFIL, evento_assinado, retorno)


async def enviar(transporte: TransporteSOAP, *, url: str, evento_assinado: bytes) -> RespostaSefaz:
    return await _nucleo.enviar(PERFIL, transporte, url=url, evento_assinado=evento_assinado)


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_REGISTRADO",
    "CSTAT_VINCULADO",
    "EVENTOS_DO_FISCO",
    "MAX_JUSTIFICATIVA",
    "MIN_JUSTIFICATIVA",
    "SEQUENCIA_CANCELAMENTO",
    "SEQUENCIA_MAXIMA",
    "SERVICO",
    "TIPO_CANCELAMENTO",
    "TIPO_CANCELAMENTO_VINCULACAO",
    "TIPO_VINCULACAO",
    "ResultadoEvento",
    "assinar",
    "enviar",
    "interpretar_retorno",
    "montar_cancelamento",
    "montar_proc",
]
