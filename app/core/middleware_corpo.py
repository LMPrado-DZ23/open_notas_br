"""Teto do corpo da requisição (ONB-074): 1 MiB, com teto próprio nas rotas que recebem arquivo.

Recusa antes de a rota ler. O `Content-Length` só serve para recusar cedo: os bytes recebidos são sempre contados, sem
depender de o servidor conferir o cabeçalho.
"""

from __future__ import annotations

import re
from collections import deque
from typing import Any

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.contrato_v2 import processamento
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, problema
from app.core.errors import Problema, validacao
from app.nfe.dfe import MAX_DOCZIP_B64

UM_MIB = 1024 * 1024
LIMITE_PADRAO = UM_MIB
#: Rota de arquivo -> teto: o arquivo que ela aceita mais a folga do envelope (multipart ou JSON).
LIMITES_DE_ARQUIVO: tuple[tuple[re.Pattern[str], int], ...] = (
    # MDF-e: a mensagem vai até 2048 KB (MOC MDF-e 3.00b, Visão Geral, p. 33,
    # `sources/oficiais/insumos-2026-12-03/mdfe/manuais/MDFe-MOC-MDF-e-Viso-Geral-Verso-3.0b-Agosto-2022.pdf`).
    (re.compile(r"/v2/mdfe/documentos$"), 2 * UM_MIB),
    (re.compile(r"/v1/transportes/mdfe(/emitir)?$"), 2 * UM_MIB),
    # Logotipo de até 1 MiB em base64 (contrato das logos).
    (re.compile(r"/v1/me/logos/[^/]+$"), 2 * UM_MIB),
    # A1 de até 1 MiB.
    (re.compile(r"/v1/me/certificados$"), 2 * UM_MIB),
    # CSV e XML autorizado de até 5 MiB.
    (re.compile(r"/v1/(lotes|representacoes)$"), 6 * UM_MIB),
    # Importação em lote da NFS-e: CSV ou TXT de até 5 MiB.
    (re.compile(r"/v2/nfse-(nacional|municipal)/importacoes$"), 6 * UM_MIB),
    # Termo de até 2.000.000 caracteres em base64.
    (re.compile(r"/v1/integra-contador/procuradores/termo$"), 3 * UM_MIB),
    # XML assinado em base64: o mesmo teto do `docZip`.
    (re.compile(r"/v1/integra-contador/transmissoes$"), MAX_DOCZIP_B64 + UM_MIB),
    # Imagem da entrega, até 14.000.000 caracteres em base64.
    (re.compile(r"/v1/transportes/cte/[^/]+/(comprovante|insucesso)-entrega$"), 15 * UM_MIB),
    (re.compile(r"/v2/(cte|cte-simplificado)/documentos/[^/]+/eventos$"), 15 * UM_MIB),
)


#: Rota que autentica antes de ler o próprio corpo: aqui ele só é contado enquanto passa, e não guardado.
LIDO_PELA_ROTA = re.compile(r"/v2/nfse-(nacional|municipal)/importacoes$")


def limite_do_caminho(caminho: str) -> int:
    return next(
        (limite for padrao, limite in LIMITES_DE_ARQUIVO if padrao.search(caminho)), LIMITE_PADRAO
    )


def _declarado(valores: list[str]) -> int | None:
    """O `Content-Length` (`None`: ausente). Repetido ou que não é um inteiro sem sinal é `ValueError`."""
    if not valores:
        return None
    valor = valores[0]
    if len(valores) > 1 or not (valor.isascii() and valor.isdigit()):
        raise ValueError("Content-Length inválido")
    # Milhares de dígitos também são `ValueError`: o próprio `int` os recusa.
    return int(valor)


def _acima_do_limite(limite: int) -> str:
    return f"o corpo passa do limite de {limite} bytes desta rota"


def _contado(receive: Receive, limite: int) -> Receive:
    """O corpo pedaço a pedaço, para quem o lê na rota: passou do teto, a leitura dela é interrompida com o 413."""
    total = 0

    async def contar() -> Message:
        nonlocal total
        mensagem = await receive()
        total += len(mensagem.get("body", b""))
        if total > limite:
            raise ErroDeCliente(CodigoErro.CORPO_GRANDE_DEMAIS, detalhe=_acima_do_limite(limite))
        return mensagem

    return contar


async def _recusar(recusa: Problema, scope: Scope, receive: Receive, send: Send) -> None:
    """A recusa sai antes da autenticação: sem saber a conta, o `/v2` não tem como provar nada (ONB-080)."""
    corpo = recusa.para_dict()
    processamento.declarar_sem_prova(scope["method"], scope["path"], corpo, status=recusa.status)
    resposta = JSONResponse(corpo, status_code=recusa.status, media_type="application/problem+json")
    await resposta(scope, receive, send)


class LimiteDoCorpo:
    """Middleware ASGI puro: o corpo é contado antes de chegar à aplicação (em `LIDO_PELA_ROTA`, enquanto ela o lê)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limite = limite_do_caminho(scope["path"])
        try:
            declarado = _declarado(Headers(scope=scope).getlist("content-length"))
        except ValueError as exc:
            await _recusar(validacao(str(exc), status=400), scope, receive, send)
            return
        lidas: deque[Message] = deque()
        total = declarado or 0
        if total <= limite and LIDO_PELA_ROTA.search(scope["path"]):
            await self.app(scope, _contado(receive, limite), send)
            return
        if total <= limite:
            total = 0
            while True:
                mensagem = await receive()
                lidas.append(mensagem)
                total += len(mensagem.get("body", b""))
                if total > limite or not mensagem.get("more_body", False):
                    break
        if total > limite:
            corpo = problema(
                CodigoErro.CORPO_GRANDE_DEMAIS,
                detalhe=_acima_do_limite(limite),
                instancia=scope["path"],
            )
            await _recusar(corpo, scope, receive, send)
            return

        async def repetir() -> Message:
            return lidas.popleft() if lidas else await receive()

        await self.app(scope, repetir, send)


def declarar_413(esquema: dict[str, Any]) -> dict[str, Any]:
    """Toda operação com corpo responde 413: o middleware vem antes das rotas, que não o declaram."""
    for caminho in esquema["paths"].values():
        for operacao in caminho.values():
            if "requestBody" in operacao:
                operacao["responses"].setdefault(
                    "413", {"description": "Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)"}
                )
    return esquema
