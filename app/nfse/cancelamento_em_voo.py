"""Cancelamento de NFS-e "em voo" (nacional e municipal ABRASF): a série `cancelamento` de `app/nfse/evento_em_voo.py`.

O pedido vai ao banco antes da rede; o segundo espera; o que ficou sem desfecho é consultado antes de qualquer reenvio. A
prova do cancelamento é gravada sempre, menos quando a fatura já consta cancelada.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import ErroDeCliente
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.tenant import Tenant
from app.nfse import evento_em_voo
from app.nfse.adapter import RespostaEvento
from app.nfse.evento_em_voo import EmVoo, Passos

INICIADO = "cancelamento_iniciado"
FALHOU = "cancelamento_falhou"
REGISTRADO = "cancelamento"
PASSOS = Passos(INICIADO, FALHOU, REGISTRADO, "o cancelamento", cancela=True)


async def iniciar(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    *,
    requisicao: dict[str, Any],
    xml: bytes,
) -> EmVoo | None:
    """Grava o pedido em voo e **confirma**. `None`: outra requisição cancelou a nota enquanto esta se preparava."""
    return await evento_em_voo.iniciar(
        sessao, tenant, invoice, passos=PASSOS, requisicao=requisicao, xml=xml
    )


async def depois_da_rede(
    sessao: AsyncSession, tenant: Tenant, invoice_id: uuid.UUID, em_voo: EmVoo
) -> tuple[Invoice, bool]:
    """A fatura relida com trava e se o pedido desta requisição ainda é o último."""
    return await evento_em_voo.depois_da_rede(sessao, tenant, invoice_id, em_voo, passos=PASSOS)


def concluido_por_outra() -> ErroDeCliente:
    return evento_em_voo.concluido_por_outra(PASSOS)


def gravar_cancelamento(
    sessao: AsyncSession,
    invoice: Invoice,
    documento: FiscalDocument,
    *,
    requisicao: dict[str, Any],
    resposta: RespostaEvento,
) -> InvoiceEvent:
    """A nota nacional cancelada, com a prova na trilha. Com a fatura travada; quem chama confirma a transação."""
    invoice.status = StatusFatura.CANCELADA
    invoice.erro = None
    documento.cancelado_em = datetime.now(UTC)
    linha = InvoiceEvent(
        tenant_id=invoice.tenant_id,
        invoice_id=invoice.id,
        fiscal_document_id=documento.id,
        tipo=REGISTRADO,
        sequencia=1,
        status="registrado",
        mensagem=f"cMotivo {requisicao.get('c_motivo')}: {requisicao.get('x_motivo')}"[:500],
        xml_evento=resposta.evento_xml.decode("utf-8", errors="replace")[:20000],
        requisicao=requisicao,
        resposta={"data_processamento": resposta.data_processamento},
    )
    sessao.add(linha)
    return linha


__all__ = [
    "FALHOU",
    "INICIADO",
    "PASSOS",
    "REGISTRADO",
    "EmVoo",
    "concluido_por_outra",
    "depois_da_rede",
    "gravar_cancelamento",
    "iniciar",
]
