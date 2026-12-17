"""A suíte não acumula aplicações: `suporte.soltar_aplicacoes` solta o que o cache do FastAPI segura."""

from __future__ import annotations

import gc
import weakref

from app.main import criar_app
from httpx import ASGITransport, AsyncClient

from tests import suporte


async def _usada() -> weakref.ref:
    app = criar_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        assert (await http.get("/openapi.json")).status_code == 200
    return weakref.ref(app)


async def test_aplicacao_usada_e_solta_da_memoria() -> None:
    referencia = await _usada()

    suporte.soltar_aplicacoes()
    gc.collect()

    assert referencia() is None
