"""Contrato HTTP da configuração e das entregas de webhook, comum ao tenant (`/v1/me/webhook`) e ao consumidor
(`/v1/consumidor/webhook`, ADR 0015). Os nomes dos modelos são os do OpenAPI: mudar um nome muda o contrato."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field

from app.contrato_v2.tipos import Estrito


class WebhookConfigIn(Estrito):
    url: str = Field(..., min_length=10, max_length=500)
    rotacionar_segredo: bool = False


class WebhookConfigOut(BaseModel):
    url: str | None
    tem_segredo: bool
    #: Só vem preenchido quando o segredo é criado ou rotacionado.
    segredo: str | None = None
    aviso: str | None = None


class EntregaOut(BaseModel):
    id: uuid.UUID
    tipo_evento: str
    url_destino: str
    status: str
    tentativas: int
    codigo_http: int | None = None
    ultimo_erro: str | None = None


__all__ = ["EntregaOut", "WebhookConfigIn", "WebhookConfigOut"]
