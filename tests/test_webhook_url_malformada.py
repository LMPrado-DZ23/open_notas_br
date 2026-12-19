"""Endereço que passa na validação e o cliente HTTP não lê: falha definitiva na fila morta, sem derrubar o worker."""

from __future__ import annotations

import uuid

import httpx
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


async def test_entrega_nao_conecta_em_endereco_interno_que_o_dns_trocou(
    cliente, sessao_db, monkeypatch
) -> None:
    """DNS rebinding na entrega: público ao validar, metadados da nuvem ao conectar."""
    criado = await cliente.post("/v1/tenants", json={"slug": "wh-dns", "nome": "Wh Dns"})
    await cliente.post(
        "/v1/me/webhook",
        json={"url": "http://cliente.example/hook"},
        headers={"X-API-Key": criado.json()["api_key"]},
    )
    tenant = await sessao_db.get(Tenant, uuid.UUID(criado.json()["id"]))
    entrega = await webhook_service.enfileirar(
        sessao_db, tenant, tipo_evento="teste", payload={"a": 1}
    )
    await sessao_db.commit()
    respostas = [["93.184.216.34"], ["169.254.169.254"]]
    conexoes: list[str] = []

    async def resolver(_host: str) -> list[str]:
        return respostas.pop(0)

    async def conectar(_self, request: httpx.Request) -> httpx.Response:
        conexoes.append(request.url.host)
        return httpx.Response(200)

    monkeypatch.setattr(webhook_service, "resolver_nome", resolver)
    monkeypatch.setattr("httpx._utils.getproxies", dict)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", conectar)

    entregue = await webhook_service.entregar(sessao_db, entrega)

    assert conexoes == []
    assert respostas == []
    assert entregue.status is not StatusWebhook.ENTREGUE
    assert entregue.ultimo_erro == "falha de rede: ConnectError"
