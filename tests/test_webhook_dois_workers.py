"""Dois workers entregando webhooks ao mesmo tempo: cada aviso sai uma vez só.

Achado da carga multi-instância (`scripts/carga_multi_instancia.py`, 3 APIs e 2 workers, 200 emissões): o receptor
recebeu 151 entregas repetidas. `pendentes_para_entrega` lia as entregas vencidas sem trava; o cron de cada worker
pegava as mesmas linhas enquanto o outro ainda as entregava, e o integrador recebia o mesmo aviso duas vezes.

A ordem aqui é imposta por eventos, não por tempo: o worker A trava dentro da primeira entrega (requisição em voo,
transação aberta), o worker B roda inteiro nesse intervalo, e só então A termina.
"""

from __future__ import annotations

import asyncio
from collections import Counter

import httpx
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.webhooks import service as webhook_service
from sqlalchemy import select

AVISOS = 3


async def test_segundo_worker_nao_reentrega_o_que_o_primeiro_tem_em_maos(
    cliente, sessao_db
) -> None:
    criado = await cliente.post(
        "/v1/tenants", json={"slug": "dois-workers", "nome": "Dois Workers"}
    )
    assert criado.status_code == 201, criado.text
    cabecalho = {"X-API-Key": criado.json()["api_key"]}
    configurado = await cliente.post(
        "/v1/me/webhook", json={"url": "https://cliente.exemplo.com/hook"}, headers=cabecalho
    )
    assert configurado.status_code in (200, 201), configurado.text

    tenant = (
        await sessao_db.execute(select(Tenant).where(Tenant.slug == "dois-workers"))
    ).scalar_one()
    for numero in range(AVISOS):
        await webhook_service.enfileirar(
            sessao_db, tenant, tipo_evento="nfse.autorizada", payload={"invoice_id": f"n{numero}"}
        )
    await sessao_db.commit()

    entregues: Counter[str] = Counter()
    a_em_voo = asyncio.Event()
    liberar_a = asyncio.Event()

    async def receptor(requisicao: httpx.Request) -> httpx.Response:
        entregues[requisicao.headers["X-Notasbr-Delivery"]] += 1
        if not a_em_voo.is_set():
            a_em_voo.set()
            await liberar_a.wait()
        return httpx.Response(204)

    fabrica = obter_sessionmaker()

    async def worker() -> dict[str, int]:
        async with (
            fabrica() as sessao,
            httpx.AsyncClient(transport=httpx.MockTransport(receptor)) as http,
        ):
            contagem = await webhook_service.processar_pendentes(sessao, cliente=http)
            await sessao.commit()
            return contagem

    worker_a = asyncio.create_task(worker())
    await a_em_voo.wait()
    contagem_b = await worker()
    liberar_a.set()
    contagem_a = await worker_a

    assert contagem_a["entregues"] == AVISOS, contagem_a
    assert contagem_b == {"entregues": 0, "pendentes": 0, "falhas": 0}, contagem_b
    assert len(entregues) == AVISOS
    assert set(entregues.values()) == {1}, f"aviso entregue mais de uma vez: {entregues}"
