"""D16 — a mesma nota/evento não vira duas entregas de webhook.

Chave canônica decidida pelo dono: `<familia>:<chave>:<tipo_evento>:<desfecho>`.
"""

from __future__ import annotations

import uuid

from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.webhooks import service as webhook_service
from sqlalchemy import func, select

CHAVE = "1" * 44
URL = "https://cliente.exemplo.com/hooks/nfe"


async def _tenant(sessao) -> Tenant:
    tenant = Tenant(
        slug=f"hook-{uuid.uuid4().hex[:8]}",
        nome="Hook LTDA",
        api_key_prefix="hook",
        api_key_hash="a" * 16,
    )
    sessao.add(tenant)
    await sessao.flush()
    return tenant


async def _total(sessao, tenant_id) -> int:
    return int(
        await sessao.scalar(
            select(func.count())
            .select_from(WebhookDelivery)
            .where(WebhookDelivery.tenant_id == tenant_id)
        )
        or 0
    )


async def test_mesmo_fato_nao_duplica(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    payload = {"chave": CHAVE, "cstat": "100"}

    primeira = await webhook_service.enfileirar(
        sessao_db, tenant, tipo_evento="nfe.autorizada", payload=payload, url=URL
    )
    segunda = await webhook_service.enfileirar(
        sessao_db, tenant, tipo_evento="nfe.autorizada", payload=dict(payload), url=URL
    )

    assert primeira is not None and segunda is not None
    assert primeira.id == segunda.id, "o mesmo fato gerou duas entregas"
    assert await _total(sessao_db, tenant.id) == 1


async def test_desfecho_diferente_e_outro_fato(sessao_db) -> None:
    tenant = await _tenant(sessao_db)

    autorizada = await webhook_service.enfileirar(
        sessao_db,
        tenant,
        tipo_evento="nfe.autorizada",
        payload={"chave": CHAVE, "cstat": "100"},
        url=URL,
    )
    cancelada = await webhook_service.enfileirar(
        sessao_db,
        tenant,
        tipo_evento="nfe.autorizada",
        payload={"chave": CHAVE, "cstat": "101"},
        url=URL,
    )

    assert autorizada is not None and cancelada is not None
    assert autorizada.id != cancelada.id
    assert await _total(sessao_db, tenant.id) == 2


async def test_entrega_sem_chave_nao_deduplica(sessao_db) -> None:
    tenant = await _tenant(sessao_db)

    primeira = await webhook_service.enfileirar(
        sessao_db, tenant, tipo_evento="lote.concluido", payload={"lote_id": "x"}, url=URL
    )
    segunda = await webhook_service.enfileirar(
        sessao_db, tenant, tipo_evento="lote.concluido", payload={"lote_id": "x"}, url=URL
    )

    assert primeira is not None and segunda is not None
    assert primeira.id != segunda.id, "sem identidade fiscal não há como deduplicar"
    assert await _total(sessao_db, tenant.id) == 2


async def test_chave_do_evento_tem_o_formato_decidido() -> None:
    chave = webhook_service._chave_do_evento("nfe.autorizada", {"chave": CHAVE, "cstat": "100"})

    assert chave == f"nfe:{CHAVE}:nfe.autorizada:100"
    assert webhook_service._chave_do_evento("lote.concluido", {"lote_id": "x"}) is None
