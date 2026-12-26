"""Vagas do envio de arquivo da importação em lote: quantos corpos de até 6 MiB o processo aceita ao mesmo tempo.

Cada envio fica na memória do começo do corpo até o fim da resposta, e só dois são lidos por vez. Sem teto, a fila
acumularia os outros. A recusa vem **antes** de ler o corpo e, por isso, antes da autenticação: a vaga é contada pela
credencial que veio no cabeçalho, sem saber se ela vale, e quem abre o envio e não o termina a perde no prazo.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections import Counter
from typing import Final

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.catalogo_erros import CodigoErro, problema
from app.core.middleware_corpo import recusar

ENVIO: Final = re.compile(r"/v2/nfse-(nacional|municipal)/importacoes$")
NO_PROCESSO: Final = 8
#: Uma empresa não ocupa todas as vagas.
POR_CREDENCIAL: Final = 4
#: Para receber o corpo inteiro: 6 MiB em 120 s pedem 0,4 Mbit/s.
PRAZO_DO_ENVIO_S = 120.0
REPETIR_EM_S: Final = 5


def _quem(scope: Scope) -> str:
    cabecalhos = Headers(scope=scope)
    credencial = cabecalhos.get("x-api-key") or cabecalhos.get("authorization") or ""
    return hashlib.sha256(credencial.encode()).hexdigest()


class VagasDoEnvio:
    """Middleware ASGI puro, por fora do que lê o corpo."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._ocupadas: Counter[str] = Counter()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or not ENVIO.search(scope["path"]):
            await self.app(scope, receive, send)
            return
        quem = _quem(scope)
        if self._ocupadas.total() >= NO_PROCESSO or self._ocupadas[quem] >= POR_CREDENCIAL:
            await self._cheia(None, scope, receive, send)
            return
        recebido = False
        prazo = asyncio.get_running_loop().time() + PRAZO_DO_ENVIO_S

        async def receber() -> Message:
            nonlocal recebido
            if recebido:
                return await receive()
            async with asyncio.timeout_at(prazo):
                mensagem = await receive()
            recebido = not mensagem.get("more_body", False)
            return mensagem

        self._ocupadas[quem] += 1
        try:
            await self.app(scope, receber, send)
        except TimeoutError:
            if recebido:
                raise  # da rota, e não do envio
            detalhe = f"o envio não terminou em {PRAZO_DO_ENVIO_S:g} s, e a vaga foi liberada"
            await self._cheia(detalhe, scope, receive, send)
        finally:
            self._ocupadas[quem] -= 1
            self._ocupadas += Counter()  # tira quem ficou com zero

    @staticmethod
    async def _cheia(detalhe: str | None, scope: Scope, receive: Receive, send: Send) -> None:
        corpo = problema(CodigoErro.IMPORTACAO_FILA_CHEIA, detalhe=detalhe, instancia=scope["path"])
        await recusar(corpo, scope, receive, send, {"Retry-After": str(REPETIR_EM_S)})
