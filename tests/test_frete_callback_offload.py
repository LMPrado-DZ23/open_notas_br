"""Regressão: callback do OAuth do frete não bloqueia o event loop.

A troca de `code` por token é `httpx.Client` (síncrono). Chamada direta na rota async, ela para o
worker durante o round-trip. A rota agora usa `asyncio.to_thread`; o teste prova pelo comportamento:
o dublê da troca registra a thread e dorme, e um ticker mede se o loop continuou andando.
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

from app.core.config import get_settings
from app.db.models.tenant import Tenant
from app.frete import service as frete_service


async def test_callback_troca_codigo_fora_do_loop(
    cliente, sessao_db, tenant_pronto, monkeypatch
) -> None:
    import asyncio

    settings = get_settings()
    tenant = await sessao_db.get_one(Tenant, uuid.UUID(tenant_pronto["tenant"]["id"]))
    state = await frete_service.abrir_pedido(sessao_db, tenant, settings)
    await sessao_db.commit()
    registro: dict[str, int] = {}

    def trocar_lento(code: str, sandbox: bool, settings=None):
        registro["thread"] = threading.get_ident()
        time.sleep(0.2)
        return frete_service.TokenOAuth(
            access_token="access",
            refresh_token="refresh",
            expira_em=datetime.now(UTC) + timedelta(hours=1),
            escopo="shipping-calculate",
        )

    monkeypatch.setattr(frete_service, "trocar_codigo_por_token", trocar_lento)

    loop = asyncio.get_running_loop()
    atrasos: list[float] = []

    async def ticker() -> None:
        while True:
            inicio = loop.time()
            await asyncio.sleep(0.01)
            atrasos.append(loop.time() - inicio - 0.01)

    vigia = asyncio.create_task(ticker())
    resposta = await cliente.get(
        "/v1/fretes/oauth/callback",
        params={"code": "codigo-do-provedor", "state": state},
        headers=tenant_pronto["cabecalho"],
    )
    vigia.cancel()

    assert resposta.status_code == 200, resposta.text
    assert registro["thread"] != threading.get_ident(), (
        "a troca de código rodou na thread do event loop: o worker ficou parado no round-trip"
    )
    assert atrasos, "o loop não rodou nenhuma volta durante o callback"
    assert max(atrasos) < 0.15, f"o loop ficou {max(atrasos) * 1000:.0f} ms parado"
