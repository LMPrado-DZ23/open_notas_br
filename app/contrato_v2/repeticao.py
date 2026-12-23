"""Repetição de pedido gravado quando `_cents` e `_ppm` ainda aceitavam texto (`"10000"`, `"100.00"`, `100.0`).

O tipo comum (`app.contrato_v2.tipos`) só aceita inteiro JSON: `"100.00"` virava 100 centavos. Mas quem gravou um pedido
assim e o repete com a mesma chave tem de receber o documento gravado, não um 422 que o leva a emitir outro. A rota de
emissão lê o corpo como antes (`tolerar_texto`), procura a chave pela mesma impressão e, sem pedido gravado, recusa com
`exigir_inteiros`, antes de conferir, numerar ou transmitir.

Rota sem `tolerar_texto` recusa o texto na validação do corpo.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, TypeAdapter, ValidationError

from app.contrato_v2.tipos import (
    MENSAGEM_SO_INTEIRO,
    InteiroDeTexto,
    encerrar_leitura_de_texto,
    lendo_texto,
)

Local = tuple[str | int, ...]
_COMO_ANTES = TypeAdapter(int)


async def tolerar_texto() -> AsyncIterator[None]:
    """Dependência da rota de emissão: o corpo é validado com o texto lido como antes e marcado."""
    with lendo_texto(InteiroDeTexto):
        yield


def _marcados(valor: object, local: Local) -> Iterator[Local]:
    if isinstance(valor, InteiroDeTexto):
        yield local
    elif isinstance(valor, BaseModel):
        for nome in type(valor).model_fields:
            yield from _marcados(getattr(valor, nome), (*local, nome))
    elif isinstance(valor, list):
        for n, item in enumerate(valor):
            yield from _marcados(item, (*local, n))


def exigir_inteiros(pedido: BaseModel) -> None:
    """422 com o campo de cada `_cents` e `_ppm` que não veio como inteiro JSON. Chame sem pedido gravado na chave: dali em
    diante a requisição só lê inteiro."""
    erros = [
        {"type": "int_type", "loc": local, "msg": MENSAGEM_SO_INTEIRO, "input": None}
        for local in _marcados(pedido, ("body",))
    ]
    if erros:
        raise RequestValidationError(erros)
    encerrar_leitura_de_texto()


def com_inteiros(valor: object) -> object:
    """Cópia do corpo guardado cru com cada `_cents` e `_ppm` no inteiro que a leitura antiga dava, para comparar."""
    if isinstance(valor, dict):
        return {
            nome: _como_antes(item)
            if str(nome).endswith(("_cents", "_ppm"))
            else com_inteiros(item)
            for nome, item in valor.items()
        }
    if isinstance(valor, list):
        return [com_inteiros(item) for item in valor]
    return valor


def _como_antes(valor: object) -> object:
    try:
        return _COMO_ANTES.validate_python(valor)
    except ValidationError:
        return valor


__all__ = ["com_inteiros", "exigir_inteiros", "tolerar_texto"]
