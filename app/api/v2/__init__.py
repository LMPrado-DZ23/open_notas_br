"""API v2: envelope único de emissão por modelo."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v2 import documentos, operacoes, representacao, webhooks

router = APIRouter()
router.include_router(documentos.router)
router.include_router(operacoes.router)
router.include_router(representacao.router)
router.include_router(webhooks.router)

__all__ = ["router"]
