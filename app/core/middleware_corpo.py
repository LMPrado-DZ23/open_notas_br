"""Teto do corpo da requisição (ONB-074): 1 MiB, com teto próprio nas rotas que recebem arquivo.

Recusa antes de a rota ler: pelo `Content-Length`, ou contando os pedaços quando ele não vem.
"""

from __future__ import annotations

import re

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.catalogo_erros import CodigoErro, problema
from app.nfe.dfe import MAX_DOCZIP_B64

UM_MIB = 1024 * 1024
LIMITE_PADRAO = UM_MIB
#: Rota de arquivo -> teto: o arquivo que ela aceita mais a folga do envelope (multipart ou JSON).
LIMITES_DE_ARQUIVO: tuple[tuple[re.Pattern[str], int], ...] = (
    # A1 de até 1 MiB.
    (re.compile(r"/v1/me/certificados$"), 2 * UM_MIB),
    # CSV e XML autorizado de até 5 MiB.
    (re.compile(r"/v1/(lotes|representacoes)$"), 6 * UM_MIB),
    # Termo de até 2.000.000 caracteres em base64.
    (re.compile(r"/v1/integra-contador/procuradores/termo$"), 3 * UM_MIB),
    # XML assinado em base64: o mesmo teto do `docZip`.
    (re.compile(r"/v1/integra-contador/transmissoes$"), MAX_DOCZIP_B64 + UM_MIB),
    # Imagem da entrega, até 14.000.000 caracteres em base64.
    (re.compile(r"/v1/transportes/cte/[^/]+/(comprovante|insucesso)-entrega$"), 15 * UM_MIB),
    (re.compile(r"/v2/(cte|cte-simplificado)/documentos/[^/]+/eventos$"), 15 * UM_MIB),
)


def limite_do_caminho(caminho: str) -> int:
    return next(
        (limite for padrao, limite in LIMITES_DE_ARQUIVO if padrao.search(caminho)), LIMITE_PADRAO
    )


class LimiteDoCorpo:
    """Middleware ASGI puro: o corpo é contado antes de chegar à aplicação."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limite = limite_do_caminho(scope["path"])
        declarado = Headers(scope=scope).get("content-length")
        lidas: list[Message] = []
        total = (
            int(declarado)
            if declarado is not None and declarado.isascii() and declarado.isdigit()
            else 0
        )
        if declarado is None:
            while total <= limite:
                mensagem = await receive()
                lidas.append(mensagem)
                total += len(mensagem.get("body", b""))
                if not mensagem.get("more_body", False):
                    break
        if total > limite:
            corpo = problema(
                CodigoErro.CORPO_GRANDE_DEMAIS,
                detalhe=f"o corpo passa do limite de {limite} bytes desta rota",
                instancia=scope["path"],
            )
            recusa = JSONResponse(
                corpo.para_dict(), status_code=corpo.status, media_type="application/problem+json"
            )
            await recusa(scope, receive, send)
            return

        async def repetir() -> Message:
            return lidas.pop(0) if lidas else await receive()

        await self.app(scope, repetir, send)
