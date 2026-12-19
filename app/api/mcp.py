"""`POST /mcp`: servidor MCP da API (transporte HTTP, JSON-RPC 2.0), com a credencial e os escopos da API (V7 §10.7)."""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from app.mcp import servidor

router = APIRouter(tags=["mcp"])

HTTP_401 = 401


@router.post(
    "/mcp",
    summary="Servidor MCP: ferramentas de consulta e, com confirmação explícita, de escrita",
    responses={
        202: {"description": "Notificação aceita, sem corpo"},
        400: {"description": "JSON-RPC inválido"},
        401: {"description": "Credencial ausente ou inválida"},
        403: {"description": "A credencial não tem o escopo de leitura"},
    },
)
async def mcp(
    request: Request,
    x_api_key: Annotated[
        str | None, Header(alias="X-API-Key", description="credencial do tenant ou do consumidor")
    ] = None,
) -> Response:
    if not x_api_key:
        raise HTTPException(
            status_code=HTTP_401,
            detail="header X-API-Key ausente — ver docs/integrations/README.md",
            headers={"WWW-Authenticate": "ApiKey"},
        )
    # A mesma porta de entrada da API: credencial inválida, revogada ou sem `leitura` para aqui, com a resposta
    # de sempre.
    entrada = await servidor.requisicao_interna(request.app, x_api_key, "GET", "/v1/eu")
    if entrada.status_code != 200:
        return Response(
            entrada.content,
            entrada.status_code,
            headers={
                nome: entrada.headers[nome]
                for nome in ("www-authenticate", "retry-after")
                if nome in entrada.headers
            },
            media_type=entrada.headers.get("content-type"),
        )
    try:
        mensagem = json.loads(await request.body())
    except (ValueError, RecursionError):
        # Fundo demais para o `json` do Python é JSON que não se lê, como o malformado.
        return JSONResponse(servidor.erro(servidor.PARSE, "JSON inválido"), status_code=400)
    resposta = await servidor.tratar(request.app, x_api_key, mensagem)
    if resposta is None:
        return Response(status_code=202)
    invalida = resposta.get("error", {}).get("code") == servidor.REQUISICAO_INVALIDA
    return JSONResponse(resposta, status_code=400 if invalida else 200)
