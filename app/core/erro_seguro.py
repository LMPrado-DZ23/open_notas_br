"""Texto de exceção que pode ser gravado em coluna, devolvido ao cliente ou posto no log.

`str(exc)` de exceção de biblioteca leva dado de quem chamou: o SQLAlchemy põe `[parameters: (...)]` (XML, CPF,
nome, segredo selado), o `signxml` e o `lxml` citam trechos do documento, o `httpx` cita a URL com a consulta. Só as
exceções do próprio `app` têm mensagem escrita por nós; as outras entram pelo tipo.
"""

from __future__ import annotations

import re
import traceback


def descrever_erro(exc: BaseException, *, limite: int = 300) -> str:
    """Mensagem da exceção do `app` (até `limite` caracteres) ou, para qualquer outra, só o nome do tipo."""
    if type(exc).__module__.split(".", 1)[0] == "app":
        texto = str(exc)[:limite]
        return f"{type(exc).__name__}: {texto}" if texto else type(exc).__name__
    return type(exc).__name__


_CNPJ_BEM_FORMADO = re.compile(r"[0-9A-Z]{12}[0-9]{2}")


def cnpj_recebido(valor: object) -> str:
    """Como o valor recebido num campo de CNPJ entra na mensagem de recusa.

    CNPJ bem formado (14 dígitos ou o alfanumérico) pode aparecer. Qualquer outra coisa não: CPF digitado no campo
    errado, com ou sem pontuação (a máscara dá 14 posições), é dado pessoal. Aí só o tamanho.
    """
    texto = str(valor)
    if _CNPJ_BEM_FORMADO.fullmatch(texto):
        return f"(recebido {texto!r})"
    return f"(recebido com {len(texto)} posições)"


_DIRETA = "The above exception was the direct cause of the following exception"
_CONTEXTO = "During handling of the above exception, another exception occurred"


def formatar_excecao(exc: BaseException, *, limite: int = 500) -> str:
    """Pilha da exceção e das encadeadas (causa e contexto), com a mensagem só das exceções do próprio `app`.

    No lugar do `traceback.format_exception`: o texto de exceção de biblioteca (SQLAlchemy, lxml, signxml, httpx...) pode
    levar dado de quem chamou. O diagnóstico fica: tipo, arquivo, linha e função de cada quadro, e a mensagem de
    `descrever_erro`. É o único ponto que escreve exceção no log (`app.core.logging`).
    """
    cadeia: list[
        tuple[BaseException, str]
    ] = []  # da exceção para a causa; o texto liga a causa a ela
    visto: set[int] = set()
    atual: BaseException | None = exc
    while atual is not None and id(atual) not in visto:
        visto.add(id(atual))
        if atual.__cause__ is not None:
            proxima, ligacao = atual.__cause__, _DIRETA
        elif atual.__context__ is not None and not atual.__suppress_context__:
            proxima, ligacao = atual.__context__, _CONTEXTO
        else:
            proxima, ligacao = None, ""
        cadeia.append((atual, ligacao))
        atual = proxima
    saida: list[str] = []
    for posicao, (erro, ligacao) in enumerate(reversed(cadeia)):
        if posicao:
            saida.append(f"\n{ligacao}:\n\n")
        quadros = "".join(traceback.format_tb(erro.__traceback__))
        cabeca = "Traceback (most recent call last):\n" if quadros else ""
        saida.append(f"{cabeca}{quadros}{descrever_erro(erro, limite=limite)}\n")
    return "".join(saida)
