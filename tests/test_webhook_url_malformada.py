"""Endereço que passa na validação e o cliente HTTP não lê: falha definitiva na fila morta, sem derrubar o worker."""

from __future__ import annotations

import uuid

import pytest
from app.db.models.dlq import ItemDLQ
from app.db.models.enums import StatusWebhook
from app.db.models.tenant import Tenant
from app.webhooks import service as webhook_service
from sqlalchemy import select


@pytest.mark.parametrize("url", ["https://cliente.test:porta/hook", "https://999.1.1.1/hook"])
async def test_entrega_a_url_malformada_falha_sem_excecao(cliente, sessao_db, url: str) -> None:
    criado = await cliente.post("/v1/tenants", json={"slug": "wh-url", "nome": "Wh Url"})
    configurado = await cliente.post(
        "/v1/me/webhook", json={"url": url}, headers={"X-API-Key": criado.json()["api_key"]}
    )
    assert configurado.status_code == 200, configurado.text
    tenant = await sessao_db.get(Tenant, uuid.UUID(criado.json()["id"]))
    entrega = await webhook_service.enfileirar(
        sessao_db, tenant, tipo_evento="teste", payload={"a": 1}
    )
    await sessao_db.commit()

    entregue = await webhook_service.entregar(sessao_db, entrega)

    assert entregue.status is StatusWebhook.FALHOU
    assert entregue.ultimo_erro == "URL de webhook malformada"
    assert entregue.proxima_tentativa is None
    assert (await sessao_db.execute(select(ItemDLQ))).scalars().all()
