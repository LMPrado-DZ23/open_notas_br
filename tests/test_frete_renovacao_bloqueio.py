"""Mede se a renovação síncrona do token bloqueia o event loop.

`renovar` chama `httpx.Client` (síncrono) de dentro de uma função async. Enquanto o provedor
responde, o loop do processo inteiro fica parado: toda outra requisição no mesmo worker espera.
"""

from __future__ import annotations

import asyncio
import base64
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.core.config import Settings
from app.frete import service


def _settings() -> Settings:
    return Settings(
        environment="test",
        nfse_adapter="mock",
        master_encryption_key=base64.b64encode(b"k" * 32).decode(),
        melhor_envio_client_id="id",
        melhor_envio_client_secret="secret",
    )


class ResultadoFalso:
    def __init__(self, item) -> None:
        self._item = item

    def scalars(self) -> ResultadoFalso:
        return self

    def first(self):
        return self._item


class SessaoFalsa:
    def add(self, objeto: object) -> None:
        return None

    async def flush(self) -> None:
        return None

    async def execute(self, consulta: object) -> ResultadoFalso:
        return ResultadoFalso(None)


async def test_renovacao_bloqueia_o_loop(monkeypatch) -> None:
    settings = _settings()
    sessao = SessaoFalsa()
    token = SimpleNamespace(
        access_token="access",
        refresh_token="refresh",
        expira_em=datetime.now(UTC) - timedelta(minutes=1),
        escopo="shipping-calculate",
    )
    credencial = await service.salvar(sessao, uuid.uuid4(), token, sandbox=True, settings=settings)

    def renovar_lento(**kwargs):
        # O provedor leva ~300 ms; a chamada é síncrona, como no cliente httpx real.
        time.sleep(0.3)
        return SimpleNamespace(
            access_token="novo",
            refresh_token="novo-refresh",
            expira_em=datetime.now(UTC) + timedelta(hours=1),
            escopo="shipping-calculate",
        )

    monkeypatch.setattr(service, "renovar", renovar_lento)

    loop = asyncio.get_running_loop()
    atrasos: list[float] = []

    async def ticker() -> None:
        while True:
            inicio = loop.time()
            await asyncio.sleep(0.01)
            atrasos.append(loop.time() - inicio - 0.01)

    vigia = asyncio.create_task(ticker())
    await service._token_valido(sessao, credencial, settings)
    vigia.cancel()

    assert atrasos, "o loop não rodou nenhuma vez durante a renovação: a chamada bloqueou tudo"
    assert max(atrasos) < 0.2, (
        f"o loop ficou {max(atrasos) * 1000:.0f} ms parado durante a renovação síncrona"
    )
