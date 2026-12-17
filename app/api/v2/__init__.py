"""API v2: envelope único de emissão por modelo."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v2 import (
    credenciais,
    documentos,
    nfse,
    operacoes,
    preflight,
    recebidos,
    representacao,
    transportes,
    vendas,
    webhooks,
)

router = APIRouter()
# Motores próprios: rotas literais (`/v2/cte/...`), antes das genéricas (`/v2/{modelo}/...`).
router.include_router(transportes.router)
router.include_router(nfse.router)
router.include_router(documentos.router)
router.include_router(operacoes.router)
router.include_router(representacao.router)
router.include_router(webhooks.router)
router.include_router(credenciais.router)
router.include_router(recebidos.router)
router.include_router(vendas.router)
router.include_router(preflight.router)

__all__ = ["router"]
