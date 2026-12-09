"""Regressão: chamada à SEFIN sai do event loop.

O cliente da SEFIN é síncrono (`httpx.Client`). Chamado direto de dentro da função async, ele para o
loop do worker durante todo o round-trip — uma emissão leva segundos. O helper `em_thread` joga a
chamada para uma thread de trabalho; este teste prova pelo comportamento, não pela implementação:
o dublê do adapter registra em qual thread rodou, e um ticker mede se o loop continuou andando.
"""

from __future__ import annotations

import threading
import time
from contextlib import suppress

import pytest
from app.core.config import Settings, get_settings
from app.nfse.adapter import SefinMockAdapter

from tests.test_emissoes_ramos import (
    cabecalho,
    configurar,
    corpo_emissao,
    criar_tenant,
    enviar_certificado,
)


@pytest.fixture
async def pronto(cliente, app_teste):
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    tenant = await criar_tenant(cliente, "thread-offload")
    await configurar(cliente, tenant)
    await enviar_certificado(cliente, tenant)
    yield {"tenant": tenant, "cabecalho": cabecalho(tenant)}
    app_teste.dependency_overrides.clear()


async def test_emissao_da_sefin_roda_fora_do_loop(cliente, pronto, monkeypatch) -> None:
    import asyncio

    original = SefinMockAdapter.emitir
    threads: dict[str, int] = {}
    chamada_iniciada = threading.Event()
    chamada_concluida = threading.Event()

    def emitir_lento(self, dps_assinada: bytes):
        threads["adapter"] = threading.get_ident()
        chamada_iniciada.set()
        time.sleep(0.5)
        try:
            return original(self, dps_assinada)
        finally:
            chamada_concluida.set()

    monkeypatch.setattr(SefinMockAdapter, "emitir", emitir_lento)

    loop = asyncio.get_running_loop()
    batidas: list[float] = []

    async def ticker() -> None:
        while True:
            await asyncio.sleep(0.01)
            batidas.append(loop.time())

    vigia = asyncio.create_task(ticker())
    requisicao = asyncio.create_task(
        cliente.post(
            "/v1/emissoes",
            json=corpo_emissao("thread-offload-0001"),
            headers=pronto["cabecalho"],
        )
    )
    try:
        prazo = loop.time() + 2
        while not chamada_iniciada.is_set() and loop.time() < prazo:
            await asyncio.sleep(0.01)

        assert chamada_iniciada.is_set(), "o dublê do adapter não iniciou"
        batidas_antes = len(batidas)
        await asyncio.sleep(0.05)
        batidas_durante_chamada = len(batidas) - batidas_antes
        concluida_durante_espera = chamada_concluida.is_set()
        resposta = await requisicao
    finally:
        vigia.cancel()
        with suppress(asyncio.CancelledError):
            await vigia

    assert resposta.status_code == 201, resposta.text
    assert threads, "o dublê do adapter não foi chamado"

    thread_do_loop = threading.get_ident()
    assert threads["adapter"] != thread_do_loop, (
        "a chamada à SEFIN rodou na thread do event loop: o worker inteiro fica parado no round-trip"
    )
    assert not concluida_durante_espera, "o adapter concluiu enquanto o loop aguardava 50 ms"
    assert batidas_durante_chamada > 0, "o loop não avançou durante a chamada bloqueante do adapter"
