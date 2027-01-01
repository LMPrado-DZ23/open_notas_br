"""O que o impresso não pôde mostrar vai na resposta da rota, nunca no papel.

O documento auxiliar é o documento fiscal que a pessoa entrega: não leva recado do sistema. Quem gera registra aqui os campos
que o XML não trouxe, e a API os devolve no cabeçalho `X-Representacao-Avisos`.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

CABECALHO = "X-Representacao-Avisos"
#: Teto do valor do cabeçalho, em caracteres: cabeçalho grande é recusado por proxy comum.
TETO = 1000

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


def valor_do_cabecalho(ausentes: Iterable[str]) -> str:
    """O valor do cabeçalho: só ASCII imprimível, no máximo `TETO` caracteres, cortado entre um nome e outro."""
    texto = unicodedata.normalize("NFKD", ", ".join(ausentes)).encode("ascii", "ignore").decode()
    valor = "campos ausentes no XML: " + "".join(c for c in texto if c.isprintable())
    if len(valor) <= TETO:
        return valor
    return valor[: TETO - len(", ...")].rsplit(", ", 1)[0] + ", ..."


def declarar_no_openapi(esquema: dict[str, Any]) -> dict[str, Any]:
    """Toda resposta 200 em PDF declara o cabeçalho: quem o manda é o middleware, fora da assinatura das rotas."""
    for caminho in esquema["paths"].values():
        for operacao in caminho.values():
            ok = operacao["responses"].get("200", {})
            if "application/pdf" in ok.get("content", {}):
                ok.setdefault("headers", {})[CABECALHO] = {
                    "description": "Presente quando falta no XML campo que o impresso mostra: os nomes deles.",
                    "schema": {"type": "string"},
                }
    return esquema
