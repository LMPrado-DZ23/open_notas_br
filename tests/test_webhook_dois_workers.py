"""Dois workers entregando webhooks ao mesmo tempo: cada aviso sai uma vez só.

Achado da carga multi-instância (`scripts/carga_multi_instancia.py`, 3 APIs e 2 workers, 200 emissões): o receptor
recebeu 151 entregas repetidas. `pendentes_para_entrega` lia as entregas vencidas sem trava; o cron de cada worker
pegava as mesmas linhas enquanto o outro ainda as entregava, e o integrador recebia o mesmo aviso duas vezes.

A ordem aqui é imposta por eventos, não por tempo: o worker A para dentro da primeira entrega (requisição em voo), o
worker B roda inteiro nesse intervalo, e só então A termina. Nenhuma linha fica travada durante a rede: o aviso em
mãos está reservado por um prazo curto, e quem cai no meio devolve o aviso quando a reserva vence.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from datetime import UTC, datetime

import httpx
import pytest
from app.db.models.enums import StatusWebhook
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.webhooks import service as webhook_service
from sqlalchemy import select

AVISOS = 3


async def _enfileirar(cliente, sessao_db) -> None:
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


async def test_segundo_worker_nao_reentrega_o_que_o_primeiro_tem_em_maos(
    cliente, sessao_db
) -> None:
    await _enfileirar(cliente, sessao_db)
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
    # Com o primeiro aviso em voo, a fila inteira segue livre: `NOWAIT` falharia se a rede segurasse alguma linha.
    async with fabrica() as outra:
        livres = await outra.scalars(select(WebhookDelivery).with_for_update(nowait=True))
        assert len(livres.all()) == AVISOS
        await outra.rollback()
    contagem_b = await worker()
    liberar_a.set()
    contagem_a = await worker_a

    assert contagem_a == {"entregues": 1, "pendentes": 0, "falhas": 0}, contagem_a
    assert contagem_b == {"entregues": AVISOS - 1, "pendentes": 0, "falhas": 0}, contagem_b
    assert len(entregues) == AVISOS
    assert set(entregues.values()) == {1}, f"aviso entregue mais de uma vez: {entregues}"


async def test_worker_que_cai_no_meio_devolve_o_aviso_quando_a_reserva_vence(
    cliente, sessao_db, monkeypatch
) -> None:
    await _enfileirar(cliente, sessao_db)
    fabrica = obter_sessionmaker()

    async def morrer(_: httpx.Request) -> httpx.Response:
        raise asyncio.CancelledError

    async def receber(_: httpx.Request) -> httpx.Response:
        return httpx.Response(204)

    async def worker(receptor) -> dict[str, int]:
        async with (
            fabrica() as sessao,
            httpx.AsyncClient(transport=httpx.MockTransport(receptor)) as http,
        ):
            return await webhook_service.processar_pendentes(sessao, cliente=http)

    with pytest.raises(asyncio.CancelledError):
        await worker(morrer)
    assert (await worker(receber))["entregues"] == AVISOS - 1, "o aviso em mãos segue reservado"

    depois = datetime.now(UTC) + webhook_service.RESERVA_DE_ENTREGA
    monkeypatch.setattr(webhook_service, "_agora", lambda: depois)
    assert (await worker(receber))["entregues"] == 1


async def test_erro_inesperado_em_um_aviso_nao_trava_os_outros(cliente, sessao_db) -> None:
    await _enfileirar(cliente, sessao_db)
    vistos: list[str] = []

    async def receptor(requisicao: httpx.Request) -> httpx.Response:
        vistos.append(requisicao.headers["X-Notasbr-Delivery"])
        if len(vistos) == 1:
            raise RuntimeError("boom")
        return httpx.Response(204)

    async with (
        obter_sessionmaker()() as sessao,
        httpx.AsyncClient(transport=httpx.MockTransport(receptor)) as http,
    ):
        contagem = await webhook_service.processar_pendentes(sessao, cliente=http)

    assert contagem == {"entregues": AVISOS - 1, "pendentes": 0, "falhas": 1}
    falhou = await sessao_db.get(WebhookDelivery, uuid.UUID(vistos[0]))
    assert falhou.status is StatusWebhook.FALHOU
    # Só o tipo: o texto de exceção de biblioteca pode levar dado de quem chamou (ver `app/core/erro_seguro.py`).
    assert falhou.ultimo_erro == "erro inesperado: RuntimeError"


async def test_rodada_para_no_limite_e_deixa_o_resto_na_fila(cliente, sessao_db) -> None:
    await _enfileirar(cliente, sessao_db)
    entregues: list[str] = []

    async def receptor(requisicao: httpx.Request) -> httpx.Response:
        entregues.append(requisicao.headers["X-Notasbr-Delivery"])
        return httpx.Response(204)

    async with (
        obter_sessionmaker()() as sessao,
        httpx.AsyncClient(transport=httpx.MockTransport(receptor)) as http,
    ):
        primeira = await webhook_service.processar_pendentes(sessao, limite=2, cliente=http)
        assert (primeira["entregues"], len(entregues)) == (2, 2)
        segunda = await webhook_service.processar_pendentes(sessao, limite=2, cliente=http)

    assert segunda["entregues"] == AVISOS - 2
    assert len(set(entregues)) == AVISOS
