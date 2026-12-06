"""Regressão: chamada à SEFIN sai do event loop.

O cliente da SEFIN é síncrono (`httpx.Client`). Chamado direto de dentro da função async, ele para o
loop do worker durante todo o round-trip — uma emissão leva segundos. O helper `em_thread` joga a
chamada para uma thread de trabalho; este teste prova pelo comportamento, não pela implementação:
o dublê do adapter registra em qual thread rodou, e um ticker mede se o loop continuou andando.
"""

from __future__ import annotations

import threading
import time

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

    def emitir_lento(self, dps_assinada: bytes):
        threads["adapter"] = threading.get_ident()
        time.sleep(0.2)
        return original(self, dps_assinada)

    monkeypatch.setattr(SefinMockAdapter, "emitir", emitir_lento)

    loop = asyncio.get_running_loop()
    atrasos: list[float] = []

    async def ticker() -> None:
        while True:
            inicio = loop.time()
            await asyncio.sleep(0.01)
            atrasos.append(loop.time() - inicio - 0.01)

    vigia = asyncio.create_task(ticker())
    resposta = await cliente.post(
        "/v1/emissoes",
        json=corpo_emissao("thread-offload-0001"),
        headers=pronto["cabecalho"],
    )
    vigia.cancel()

    assert resposta.status_code == 201, resposta.text
    assert threads, "o dublê do adapter não foi chamado"

    thread_do_loop = threading.get_ident()
    assert threads["adapter"] != thread_do_loop, (
        "a chamada à SEFIN rodou na thread do event loop: o worker inteiro fica parado no round-trip"
    )
    assert atrasos, "o loop não rodou nenhuma volta durante a emissão"
    assert max(atrasos) < 0.15, (
        f"o loop ficou {max(atrasos) * 1000:.0f} ms parado durante a emissão"
    )
