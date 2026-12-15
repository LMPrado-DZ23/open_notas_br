"""Texto de exceção que pode ser gravado em coluna, devolvido ao cliente ou posto no log.

`str(exc)` de exceção de biblioteca leva dado de quem chamou: o SQLAlchemy põe `[parameters: (...)]` (XML, CPF,
nome, segredo selado), o `signxml` e o `lxml` citam trechos do documento, o `httpx` cita a URL com a consulta. Só as
exceções do próprio `app` têm mensagem escrita por nós; as outras entram pelo tipo.
"""

from __future__ import annotations


def descrever_erro(exc: BaseException, *, limite: int = 300) -> str:
    """Mensagem da exceção do `app` (até `limite` caracteres) ou, para qualquer outra, só o nome do tipo."""
    if type(exc).__module__.split(".", 1)[0] == "app":
        texto = str(exc)[:limite]
        return f"{type(exc).__name__}: {texto}" if texto else type(exc).__name__
    return type(exc).__name__


def pilha_sem_mensagem(exc: BaseException) -> str:
    """Pilha de chamadas da exceção, sem o texto dela nem o das exceções encadeadas.

    `logger.exception` grava `str(exc)` junto da pilha (e a de `__cause__`). Para exceção de biblioteca esse texto pode
    levar dado de quem chamou; aqui sai só o caminho (arquivo, linha, função e a linha de código).
    """
    import traceback

    return "".join(traceback.format_tb(exc.__traceback__))
