"""O contrato publicado: `/openapi.json`, `/docs`, `/redoc`, `/llms.txt` e `/api.md` (V7 §10.7).

Públicas: descrevem rotas, não dados. Todas entregam o arquivo versionado, que o CI confere igual ao código
(`app.documentacao`).
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Request
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from app import documentacao

router = APIRouter(tags=["meta"])
_LEITURA = ["GET", "HEAD"]
_TITULO = "open_notas_br"


def _prefixo(request: Request) -> str:
    """O caminho em que um proxy publica a API (`root_path`), a única parte do contrato que muda por instalação."""
    return str(request.scope.get("root_path", "")).rstrip("/")


@router.api_route("/openapi.json", methods=_LEITURA, include_in_schema=False)
async def openapi(request: Request) -> Response:
    corpo = documentacao.publicado(documentacao.OPENAPI)
    if prefixo := _prefixo(request):
        corpo = f'{{"servers":{json.dumps([{"url": prefixo}])},{corpo[1:]}'
    return Response(corpo, media_type="application/json")


@router.api_route("/docs", methods=_LEITURA, include_in_schema=False)
async def swagger(request: Request) -> HTMLResponse:
    return get_swagger_ui_html(
        openapi_url=f"{_prefixo(request)}/openapi.json", title=f"{_TITULO} - Swagger UI"
    )


@router.api_route("/redoc", methods=_LEITURA, include_in_schema=False)
async def redoc(request: Request) -> HTMLResponse:
    return get_redoc_html(
        openapi_url=f"{_prefixo(request)}/openapi.json", title=f"{_TITULO} - ReDoc"
    )


@router.get(
    "/llms.txt",
    response_class=PlainTextResponse,
    summary="Índice da API para agentes (llms.txt), gerado do OpenAPI",
)
async def llms_txt() -> PlainTextResponse:
    return PlainTextResponse(documentacao.publicado(documentacao.LLMS))


@router.get(
    "/api.md",
    response_class=PlainTextResponse,
    responses={200: {"content": {"text/markdown": {}}, "description": "Referência em Markdown"}},
    summary="Referência completa da API em Markdown, gerada do OpenAPI",
)
async def api_markdown() -> PlainTextResponse:
    return PlainTextResponse(
        documentacao.publicado(documentacao.REFERENCIA),
        media_type="text/markdown; charset=utf-8",
    )
