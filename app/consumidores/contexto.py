"""Consumidor e tenant da requisição (ou do trabalho do worker) em curso, para quem não recebe a requisição.

A autenticação (`app/api/deps.py` e `app/consumidores/deps.py`) grava aqui o consumidor que agiu — o dono do tenant
ou o vinculado, conforme a credencial — e o tenant da chave. Leem daqui:

- `app.core.auditoria.registrar`: cada evento da trilha fica atribuído ao consumidor sem que as ~30 chamadas
  existentes mudem de assinatura;
- as colunas de atribuição (`consumidor_de_origem`, migration 0045): documento, lote e item de DLQ nascem com o
  consumidor que os originou;
- o filtro de logging (`app.core.logging.FiltroContexto`): toda linha de log carrega `consumidor_id` e `tenant_id`.

Cada requisição roda em tarefa própria (o `BaseHTTPMiddleware` do app abre uma tarefa por chamada), com cópia do
contexto: o valor gravado numa requisição não aparece em outra. O worker não tem requisição: ele restaura o
consumidor e o tenant do trabalho que processa com `usando(...)`, que devolve o valor anterior ao sair.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_CONSUMIDOR: ContextVar[uuid.UUID | None] = ContextVar("consumidor_da_requisicao", default=None)
_TENANT: ContextVar[uuid.UUID | None] = ContextVar("tenant_da_requisicao", default=None)
_DONO: ContextVar[uuid.UUID | None] = ContextVar("dono_do_tenant_da_requisicao", default=None)


def definir(
    consumidor_id: uuid.UUID | None,
    tenant_id: uuid.UUID | None,
    dono_id: uuid.UUID | None = None,
) -> None:
    """Grava o consumidor e o tenant da requisição em curso (tenant `None` = credencial de consumidor).

    `dono_id` é o consumidor dono do tenant: difere de `consumidor_id` quando quem age é um vinculado.

    Os dois primeiros são obrigatórios: com o tenant opcional, quem gravasse só o consumidor zeraria em silêncio o tenant que
    outra autenticação da mesma requisição já tinha posto, e o log e a atribuição perderiam o tenant sem erro.
    """
    _CONSUMIDOR.set(consumidor_id)
    _TENANT.set(tenant_id)
    _DONO.set(dono_id)


def atual() -> uuid.UUID | None:
    """Consumidor da requisição em curso, ou `None` fora de requisição autenticada."""
    return _CONSUMIDOR.get()


def tenant_atual() -> uuid.UUID | None:
    """Tenant da credencial da requisição em curso, ou `None` (credencial de consumidor ou fora de requisição)."""
    return _TENANT.get()


def dono_atual() -> uuid.UUID | None:
    """Consumidor dono do tenant da requisição em curso, ou `None` sem tenant ou fora de requisição."""
    return _DONO.get()


@contextmanager
def usando(
    consumidor_id: uuid.UUID | None,
    tenant_id: uuid.UUID | None,
    dono_id: uuid.UUID | None = None,
) -> Iterator[None]:
    """Contexto do trabalho assíncrono: restaura quem originou e devolve o valor anterior ao sair.

    O worker processa trabalhos de consumidores diferentes na mesma tarefa; sem devolver o anterior, o consumidor
    de um lote ficaria grudado no trabalho seguinte. `dono_id` é o consumidor dono do tenant, para quem já o tem sem consulta
    nova; omitido, vale `None` lá dentro, e não o do trabalho anterior.
    """
    marca_consumidor = _CONSUMIDOR.set(consumidor_id)
    marca_tenant = _TENANT.set(tenant_id)
    marca_dono = _DONO.set(dono_id)
    try:
        yield
    finally:
        _DONO.reset(marca_dono)
        _TENANT.reset(marca_tenant)
        _CONSUMIDOR.reset(marca_consumidor)


__all__ = ["atual", "definir", "dono_atual", "tenant_atual", "usando"]
