"""`POST /v2/webhooks/entregas/{entrega_id}/reprocessar` — reenviar uma entrega de webhook que falhou (ONB-060).

A entrega volta para a fila do worker (`pending`, próxima tentativa agora) **sem virar outra**: o mesmo
registro, o mesmo `X-Notasbr-Delivery`, o mesmo corpo e a mesma `sequencia_aviso`. Quem recebe deduplica pelo
`X-Notasbr-Delivery` e ignora aviso mais velho que o último aplicado, então reprocessar nunca duplica aviso.

Idempotente: entrega pendente ou já entregue não muda (responde o estado atual). Entrega de outro tenant ou
inexistente → `404` com o mesmo corpo.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import StatusWebhook
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.db.session import get_session

router = APIRouter(tags=["contrato-v2"])

#: Estados terminados sem entrega: só eles voltam para a fila.
REPROCESSAVEIS = frozenset({StatusWebhook.FALHOU, StatusWebhook.ESGOTADO})


class EntregaV2Out(BaseModel):
    id: uuid.UUID
    tipo_evento: str
    status: str
    tentativas: int
    reprocessada: bool


@router.post(
    "/webhooks/entregas/{entrega_id}/reprocessar",
    response_model=EntregaV2Out,
    summary="Recoloca na fila uma entrega de webhook que falhou (mesma entrega, sem duplicar aviso)",
    responses={404: {"description": "Entrega inexistente para este tenant"}},
)
async def reprocessar_entrega(
    entrega_id: uuid.UUID,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> EntregaV2Out:
    entrega = await db.scalar(
        select(WebhookDelivery)
        .where(
            WebhookDelivery.id == entrega_id,
            WebhookDelivery.tenant_id == tenant.id,
            # A entrega para o webhook de um consumidor vinculado não é do tenant (ADR 0015).
            WebhookDelivery.consumidor_id.is_(None),
        )
        .with_for_update()
    )
    if entrega is None:
        raise ErroDeCliente(
            CodigoErro.ENTREGA_NAO_ENCONTRADA,
            detalhe=f"entrega {entrega_id} não existe para este tenant",
        )
    reprocessada = entrega.status in REPROCESSAVEIS
    if reprocessada:
        entrega.status = StatusWebhook.PENDENTE
        entrega.proxima_tentativa = datetime.now(UTC)
        await auditoria.registrar(
            db,
            acao="v2.webhook.reprocessar",
            recurso_tipo="webhook_entrega",
            ator=tenant.api_key_prefix,
            tenant_id=tenant.id,
            recurso_id=str(entrega.id),
            resultado="pendente",
        )
        await db.commit()
    return EntregaV2Out(
        id=entrega.id,
        tipo_evento=entrega.tipo_evento,
        status=entrega.status.value,
        tentativas=entrega.tentativas,
        reprocessada=reprocessada,
    )


__all__ = ["router"]
