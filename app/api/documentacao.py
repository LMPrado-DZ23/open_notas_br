"""`GET /llms.txt` e `GET /api.md`: a documentação da API para agentes, gerada do OpenAPI vivo (V7 §10.7).

Públicas como o `/openapi.json`: descrevem rotas, não dados.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from app import documentacao

router = APIRouter(tags=["meta"])


@router.get(
    "/llms.txt",
    response_class=PlainTextResponse,
    summary="Índice da API para agentes (llms.txt), gerado do OpenAPI",
)
async def llms_txt(request: Request) -> PlainTextResponse:
    return PlainTextResponse(documentacao.llms_txt(request.app.openapi()))


@router.get(
    "/api.md",
    response_class=PlainTextResponse,
    responses={200: {"content": {"text/markdown": {}}, "description": "Referência em Markdown"}},
    summary="Referência completa da API em Markdown, gerada do OpenAPI",
)
async def api_markdown(request: Request) -> PlainTextResponse:
    return PlainTextResponse(
        documentacao.markdown_da_api(request.app.openapi()),
        media_type="text/markdown; charset=utf-8",
    )
