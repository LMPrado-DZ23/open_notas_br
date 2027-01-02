"""API v2: envelope único de emissão por modelo."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v2 import (
    contingencia,
    credenciais,
    dce,
    documentos,
    importacoes,
    nfag,
    nfcom,
    nfgas,
    nfse,
    nfse_municipal,
    nfse_municipal_lotes,
    operacoes,
    pendentes,
    preflight,
    previa,
    recebidos,
    recebidos_eventos,
    representacao,
    transportes,
    vendas,
    webhooks,
)

router = APIRouter()
# Motores próprios (`documentos.MOTORES_PROPRIOS`): rotas literais (`/v2/cte/...`, `/v2/dce/...`), antes das
# genéricas (`/v2/{modelo}/...`), que as capturariam.
# Antes de `documentos`: `/nfse-nacional/previa`, `/cte/previa`... não caem em `/{modelo}/previa`.
router.include_router(previa.router)
router.include_router(transportes.router)
router.include_router(nfse.router)
router.include_router(nfse_municipal.router)
router.include_router(nfse_municipal_lotes.router)
router.include_router(importacoes.router)
router.include_router(nfcom.router)
router.include_router(nfag.router)
router.include_router(nfgas.router)
router.include_router(dce.router)
router.include_router(documentos.router)
router.include_router(contingencia.router)
router.include_router(operacoes.router_nfse)
router.include_router(operacoes.router)
router.include_router(representacao.router)
router.include_router(webhooks.router)
router.include_router(credenciais.router)
router.include_router(recebidos.router)
router.include_router(recebidos_eventos.router)
router.include_router(vendas.router)
router.include_router(preflight.router)
router.include_router(pendentes.router)

__all__ = ["router"]
