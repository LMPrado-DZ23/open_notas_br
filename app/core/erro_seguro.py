"""Texto de exceção que pode ser gravado em coluna, devolvido ao cliente ou posto no log.

`str(exc)` de exceção de biblioteca leva dado de quem chamou: o SQLAlchemy põe `[parameters: (...)]` (XML, CPF,
nome, segredo selado), o `signxml` e o `lxml` citam trechos do documento, o `httpx` cita a URL com a consulta. Só as
exceções do próprio `app` têm mensagem escrita por nós; as outras entram pelo tipo.
"""

from __future__ import annotations

import re
import traceback
from typing import Any

from notasbr.cadastros import forma_cnpj


def descrever_erro(exc: BaseException, *, limite: int = 300) -> str:
    """Mensagem da exceção do `app` (até `limite` caracteres) ou, para qualquer outra, só o nome do tipo."""
    if type(exc).__module__.split(".", 1)[0] == "app":
        texto = str(exc)[:limite]
        return f"{type(exc).__name__}: {texto}" if texto else type(exc).__name__
    return type(exc).__name__


def cnpj_recebido(valor: object) -> str:
    """Como o valor recebido num campo de CNPJ entra na mensagem de recusa.

    CNPJ bem formado (14 dígitos ou o alfanumérico) pode aparecer. Qualquer outra coisa não: CPF digitado no campo
    errado, com ou sem pontuação (a máscara dá 14 posições), é dado pessoal. Aí só o tamanho.
    """
    texto = str(valor)
    if forma_cnpj(texto):
        return f"(recebido {texto!r})"
    return f"(recebido com {len(texto)} posições)"


#: Cabeça da mensagem do libxml2: o elemento (e o atributo), o nome da faceta e, antes do valor, "The value".
_CABECA_XSD = r"Element '[^']*'(?:, attribute '[^']*')?: "
_VALOR_XSD = re.compile(
    rf"(?s)({_CABECA_XSD}(?:\[facet '\w+'\] )?(?:The value )?)'.*'(?= (?:is (?:not|less|greater)|has|does) )"
)
#: Moldes que só citam nomes do leiaute.
_SEM_VALOR_XSD = re.compile(
    rf"{_CABECA_XSD}(?:\[facet '\w+'\] The value has a length |This element is not |Missing child element|"
    r"Character content |Element content |The attribute '|No matching global )"
)


def falha_do_xsd(erro: Any) -> str:
    """A entrada do `error_log` do lxml com o elemento, a regra e a linha, sem o valor recusado.

    A mensagem do validador cita o valor do documento (nome, CPF, endereço). Molde desconhecido sai só com o elemento:
    antes perder a regra do que mostrar um valor.
    """
    texto, trocas = _VALOR_XSD.subn(r"\1(valor omitido)", erro.message, count=1)
    if not trocas and not _SEM_VALOR_XSD.match(texto):
        cabeca = re.match(_CABECA_XSD, texto)
        texto = f"{cabeca[0] if cabeca else ''}fora do leiaute"
    return f"{texto} (linha {erro.line})"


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
