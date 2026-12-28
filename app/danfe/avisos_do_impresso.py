"""O que o impresso não pôde mostrar vai na resposta da rota, nunca no papel.

O documento auxiliar é o documento fiscal que a pessoa entrega: não leva recado do sistema. Quem gera registra aqui os campos
que o XML não trouxe, e a API os devolve no cabeçalho `X-Representacao-Avisos`.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

CABECALHO = "X-Representacao-Avisos"

#: A lista é a mesma nas cópias do contexto (tarefa do middleware, thread que desenha), então o que elas anotam chega.
_AUSENTES: ContextVar[list[str] | None] = ContextVar("impresso_ausentes", default=None)


@contextmanager
def coletar() -> Iterator[list[str]]:
    ausentes: list[str] = []
    marca = _AUSENTES.set(ausentes)
    try:
        yield ausentes
    finally:
        _AUSENTES.reset(marca)


def registrar_ausentes(campos: Iterable[str]) -> None:
    """Anota os nomes dos campos (nomes do motor, nunca texto do XML). Sem coleta ativa, não faz nada."""
    ausentes = _AUSENTES.get()
    if ausentes is not None:
        ausentes.extend(c for c in campos if c not in ausentes)
