"""Execução de chamadas síncronas à SEFIN fora do event loop.

O cliente da SEFIN é `httpx.Client` — síncrono. Chamá-lo direto de uma função `async` para o loop do
worker durante todo o round-trip; uma emissão leva segundos, e nesse tempo nenhuma outra requisição
do processo anda. `em_thread` devolve o controle ao loop enquanto a chamada roda em thread separada.

O cliente continua síncrono de propósito: `to_thread` mantém as chamadas de teste (dublês síncronos)
e a assinatura do `Protocol` intactas, sem reescrever o adapter inteiro para async.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any


async def em_thread[T](fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Executa uma função síncrona em thread de trabalho e devolve o resultado."""
    return await asyncio.to_thread(fn, *args, **kwargs)
