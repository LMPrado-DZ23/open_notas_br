"""`POST /mcp`: servidor MCP da API (transporte HTTP, JSON-RPC 2.0), com a credencial e os escopos da API (V7 §10.7)."""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import credencial_da_chave
from app.db.session import get_session
from app.mcp import servidor
from app.tenants.service import (
    CredencialExpirada,
    CredencialInvalida,
    CredencialRevogada,
    TenantSuspenso,
)

router = APIRouter(tags=["mcp"])

HTTP_401 = 401


@router.post(
    "/mcp",
    summary=(
        "Servidor MCP: consultar, emitir, corrigir, cancelar, inutilizar e imprimir pelas rotas da API, "
        "conforme o escopo da credencial"
    ),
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
    db: AsyncSession = Depends(get_session),
) -> Response:
    """JSON-RPC 2.0, uma mensagem por requisição (`initialize`, `ping`, `tools/list`, `tools/call`).

    Cada ferramenta chama uma rota desta API com a mesma `X-API-Key`; `tools/list` mostra só as que os escopos da
    credencial alcançam. Escrita (emissão, evento, inutilização, reconsulta, recebidos) tem duas etapas: a primeira
    chamada devolve um token de confirmação, a segunda executa; toda chamada de escrita entra na trilha de
    auditoria do tenant. Emissão, evento e inutilização são idempotentes pela chave da rota. O contrato
    (ferramentas, escopos, `inputSchema` e formato de resposta) está versionado em `docs/MCP-CONTRATO.json`.
    """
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
    # Escopos, tenant e consumidor da chave: a lista de ferramentas e a trilha dependem deles. É a mesma
    # autenticação da rota; a chave só deixa de valer entre as duas leituras se for revogada nesse instante.
    try:
        credencial = await credencial_da_chave(db, x_api_key)
    except (CredencialInvalida, CredencialRevogada, CredencialExpirada, TenantSuspenso):
        raise HTTPException(
            status_code=HTTP_401,
            detail="credencial inválida",
            headers={"WWW-Authenticate": "ApiKey"},
        ) from None
    await db.rollback()
    try:
        mensagem = json.loads(await request.body())
    except (ValueError, RecursionError):
        # Fundo demais para o `json` do Python é JSON que não se lê, como o malformado.
        return JSONResponse(servidor.erro(servidor.PARSE, "JSON inválido"), status_code=400)
    contexto = servidor.Contexto(credencial=credencial, sessao=db)
    resposta = await servidor.tratar(request.app, x_api_key, contexto, mensagem)
    if resposta is None:
        return Response(status_code=202)
    invalida = resposta.get("error", {}).get("code") == servidor.REQUISICAO_INVALIDA
    return JSONResponse(resposta, status_code=400 if invalida else 200)
