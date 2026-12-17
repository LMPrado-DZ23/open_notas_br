"""Eventos do emitente da NFCom pelo núcleo comum (`app.dfe_servicos.evento`): os nomes que os testes e o leiaute usam.

MOC NFCom 1.00a, Visão Geral: §5.1.1 (`eventoNFCom`), §6.1 (`evCancNFCom`; L02: `nSeqEvento` 1) e §5.1.7 (135
registra e vincula, 136 sem vincular, 134 com a NFCom em outra situação; 631 duplicidade). NT NFCom 2026.001 v1.01
§3 e §4: vinculação do pagamento (110300) e o cancelamento dela (110301). Eventos de marcação do Fisco (§3.6.2):
os do perfil.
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


def interpretar_retorno(raiz: etree._Element) -> ResultadoEvento:
    return _nucleo.interpretar_retorno(PERFIL, raiz)


def montar_proc(evento_assinado: bytes, retorno: etree._Element) -> bytes:
    return _nucleo.montar_proc(PERFIL, evento_assinado, retorno)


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
    "interpretar_retorno",
    "montar_cancelamento",
    "montar_proc",
]
