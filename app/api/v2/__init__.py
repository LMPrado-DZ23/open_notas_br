"""API v2: envelope único de emissão por modelo."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v2 import documentos

router = APIRouter()
router.include_router(documentos.router)

__all__ = ["router"]
