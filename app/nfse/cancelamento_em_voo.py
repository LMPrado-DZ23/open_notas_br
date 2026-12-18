"""Cancelamento de NFS-e "em voo": o pedido vai ao banco antes da rede (nacional e municipal ABRASF).

O mesmo desenho da emissão (`app/nfse/tentativa.py`), sem coluna nova:

- **antes da rede**, com a fatura travada, o evento `cancelamento_iniciado` guarda o pedido assinado; o commit confirma e
  solta as travas. Se o processo cair depois de o autorizador aceitar, sobra o registro de que havia um pedido fora;
- **enquanto ele vale** (`RESERVA`), outro pedido recebe `IDEMPOTENCIA_EM_ANDAMENTO`, e nada é enviado;
- **sem desfecho conhecido** (vencido, ou encerrado em dúvida), o pedido seguinte pergunta ao autorizador antes de
  enviar, e só manda de novo se ele mostrar que a nota não está cancelada;
- **depois da rede**, a fatura é relida com trava. O `id` do evento é a identidade do dono: só ele grava falha. A prova do
  cancelamento é gravada sempre, menos quando a fatura já consta cancelada.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice, InvoiceEvent
from app.db.models.tenant import Tenant
from app.nfse.errors import TipoErroFiscal
from app.nfse.tentativa import RESERVA

INICIADO = "cancelamento_iniciado"
FALHOU = "cancelamento_falhou"
REGISTRADO = "cancelamento"


@dataclass(frozen=True, slots=True)
class EmVoo:
    """O pedido gravado por esta requisição."""

    evento_id: uuid.UUID
    #: Houve um pedido anterior sem desfecho conhecido: a nota já pode estar cancelada lá fora.
    consultar_antes: bool


async def _ultimo(sessao: AsyncSession, invoice_id: uuid.UUID) -> tuple[InvoiceEvent, bool] | None:
    """O último passo do cancelamento da fatura e se ele está dentro da reserva, pelo relógio do banco."""
    linha = (
        await sessao.execute(
            select(InvoiceEvent, InvoiceEvent.created_at > func.now() - RESERVA)
            .where(
                InvoiceEvent.invoice_id == invoice_id,
                InvoiceEvent.tipo.in_((INICIADO, FALHOU, REGISTRADO)),
            )
            .order_by(InvoiceEvent.created_at.desc(), InvoiceEvent.id)
            .limit(1)
        )
    ).first()
    return None if linha is None else (linha[0], bool(linha[1]))


async def _travar(sessao: AsyncSession, tenant: Tenant, invoice_id: uuid.UUID) -> Invoice:
    fatura: Invoice = (
        await sessao.scalars(
            select(Invoice)
            .where(Invoice.id == invoice_id, Invoice.tenant_id == tenant.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()
    return fatura


async def iniciar(
    sessao: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
    *,
    requisicao: dict[str, Any],
    xml: bytes,
) -> EmVoo | None:
    """Grava o pedido em voo e **confirma**. `None`: outra requisição cancelou a nota enquanto esta se preparava."""
    invoice = await _travar(sessao, tenant, invoice.id)
    if invoice.status is StatusFatura.CANCELADA:
        return None
    ultimo = await _ultimo(sessao, invoice.id)
    consultar_antes = False
    if ultimo is not None:
        anterior, recente = ultimo
        if anterior.tipo == INICIADO and recente:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
                detalhe=(
                    "o cancelamento desta nota já foi enviado por outra requisição e a resposta ainda não chegou; nada "
                    "foi reenviado. Repita o pedido em alguns minutos para ver o desfecho"
                ),
            )
        consultar_antes = anterior.tipo == INICIADO or (
            anterior.tipo == FALHOU
            and (anterior.resposta or {}).get("tipo") == TipoErroFiscal.AMBIGUO.value
        )
    evento = InvoiceEvent(
        tenant_id=tenant.id,
        invoice_id=invoice.id,
        tipo=INICIADO,
        sequencia=1,
        status="enviando",
        mensagem="pedido de cancelamento gravado antes do envio",
        requisicao=requisicao,
        xml_evento=xml.decode("utf-8"),
        created_at=func.clock_timestamp(),
    )
    sessao.add(evento)
    await sessao.commit()
    return EmVoo(evento_id=evento.id, consultar_antes=consultar_antes)


async def depois_da_rede(
    sessao: AsyncSession, tenant: Tenant, invoice_id: uuid.UUID, em_voo: EmVoo
) -> tuple[Invoice, bool]:
    """A fatura relida com trava e se o pedido desta requisição ainda é o último."""
    invoice = await _travar(sessao, tenant, invoice_id)
    ultimo = await _ultimo(sessao, invoice_id)
    return invoice, ultimo is not None and ultimo[0].id == em_voo.evento_id


def concluido_por_outra() -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
        detalhe=(
            "outra requisição retomou o cancelamento desta nota enquanto esta aguardava o autorizador; repita o pedido "
            "para ver o desfecho"
        ),
    )


__all__ = [
    "FALHOU",
    "INICIADO",
    "REGISTRADO",
    "EmVoo",
    "concluido_por_outra",
    "depois_da_rede",
    "iniciar",
]
