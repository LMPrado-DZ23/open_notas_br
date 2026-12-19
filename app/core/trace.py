"""Contexto de trace (W3C Trace Context) na borda da API, sem dependência nova.

O que existe: a API **aceita** o `traceparent` do chamador (ou gera um), devolve o seu em toda resposta e
marca **todo** registro de log emitido durante a requisição com `trace_id`, `span_id` e `request_id`, venha o
registro de onde vier (`app.nfse`, `app.webhooks`, biblioteca). Com isso, o trace do parceiro e o log do motor
se correlacionam pelo mesmo `trace_id`.

Spans e exportação OTLP são opcionais e moram em `app.core.rastreamento` (ADR 0003); ligados, o contexto daqui leva os
ids do span da requisição (`com_span`). O que **não** existe é a propagação do contexto até o worker: a fila é uma
tabela, e carregar o contexto exigiria coluna nova.

O `traceparent` de entrada é **dado não confiável**: só vale se casar `00-<32 hex>-<16 hex>-<2 hex>` com ids
não nulos; qualquer outra coisa é descartada e a API começa um trace novo. Nada do cabeçalho é copiado
cru para o log.
"""

from __future__ import annotations

import logging
import re
import secrets
from contextvars import ContextVar, Token
from dataclasses import dataclass, replace

_TRACEPARENT = re.compile(
    r"^00-(?P<trace>[0-9a-f]{32})-(?P<span>[0-9a-f]{16})-(?P<flags>[0-9a-f]{2})$"
)
_ZEROS_TRACE = "0" * 32
_ZEROS_SPAN = "0" * 16


@dataclass(frozen=True, slots=True)
class ContextoTrace:
    """Trace da requisição: `span_id` é o span **desta** API; `pai` é o do chamador, quando veio."""

    trace_id: str
    span_id: str
    flags: str = "01"
    pai: str | None = None
    request_id: str | None = None

    def traceparent(self) -> str:
        return f"00-{self.trace_id}-{self.span_id}-{self.flags}"


_atual: ContextVar[ContextoTrace | None] = ContextVar("contexto_trace", default=None)


def _novo_span() -> str:
    return secrets.token_hex(8)


def iniciar(traceparent: str | None, *, request_id: str | None = None) -> ContextoTrace:
    """Contexto desta requisição: continua o trace do chamador se o cabeçalho for válido; senão começa um."""
    casado = _TRACEPARENT.match((traceparent or "").strip().lower())
    if casado and casado["trace"] != _ZEROS_TRACE and casado["span"] != _ZEROS_SPAN:
        return ContextoTrace(
            trace_id=casado["trace"],
            span_id=_novo_span(),
            flags=casado["flags"],
            pai=casado["span"],
            request_id=request_id,
        )
    return ContextoTrace(
        trace_id=secrets.token_hex(16), span_id=_novo_span(), request_id=request_id
    )


def com_span(
    contexto: ContextoTrace, *, trace_id: int, span_id: int, amostrado: bool
) -> ContextoTrace:
    """O mesmo contexto com os ids do span exportado: log, `traceparent` da resposta e coletor falam do mesmo trace."""
    return replace(
        contexto,
        trace_id=f"{trace_id:032x}",
        span_id=f"{span_id:016x}",
        flags="01" if amostrado else "00",
    )


def definir(contexto: ContextoTrace) -> Token[ContextoTrace | None]:
    return _atual.set(contexto)


def restaurar(token: Token[ContextoTrace | None]) -> None:
    _atual.reset(token)


def atual() -> ContextoTrace | None:
    return _atual.get()


class FiltroTrace(logging.Filter):
    """Acrescenta `trace_id`, `span_id` e `request_id` a todo registro emitido dentro de uma requisição.

    Não sobrescreve o que o registro já traz (o log da requisição passa `request_id` explícito) e não
    acrescenta nada fora de requisição: log de boot e de worker continuam como eram.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        contexto = _atual.get()
        if contexto is not None:
            record.__dict__.setdefault("trace_id", contexto.trace_id)
            record.__dict__.setdefault("span_id", contexto.span_id)
            if contexto.request_id:
                record.__dict__.setdefault("request_id", contexto.request_id)
        return True
