"""Consumidor da requisição em curso, para quem não recebe a requisição (auditoria).

A autenticação (`app/api/deps.py` e `app/consumidores/deps.py`) grava aqui o consumidor que agiu — o dono do tenant
ou o vinculado, conforme a credencial. `app.core.auditoria.registrar` lê daqui, e assim cada evento da trilha fica
atribuído ao consumidor sem que as ~30 chamadas existentes mudem de assinatura.

Cada requisição roda em tarefa própria (o `BaseHTTPMiddleware` do app abre uma tarefa por chamada), com cópia do
contexto: o valor gravado numa requisição não aparece em outra. Fora de requisição (worker) o valor é `None`.
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar

_CONSUMIDOR: ContextVar[uuid.UUID | None] = ContextVar("consumidor_da_requisicao", default=None)


def definir(consumidor_id: uuid.UUID | None) -> None:
    """Grava o consumidor da requisição em curso."""
    _CONSUMIDOR.set(consumidor_id)


def atual() -> uuid.UUID | None:
    """Consumidor da requisição em curso, ou `None` fora de requisição autenticada."""
    return _CONSUMIDOR.get()


__all__ = ["atual", "definir"]
