"""Conta de pedido grande no processo à parte do PDF (`app.danfe.fora_do_laco`), com vagas e filhos próprios.

Uma venda de 990 itens são segundos de Python puro. Numa thread ela disputa o GIL com a API inteira: com 12 pedidos desses de
uma empresa, as outras esperavam mais de 15 s por qualquer resposta. Aqui cada empresa tem uma conta em andamento e três em
espera, como o logotipo; o que passa disso recebe `503 CALCULO_OCUPADO`, com `Retry-After`.

Validar o pedido e escrever a resposta (12 MB em 990 itens) também são CPU: vão junto com a conta. Por isso a rota recebe o
corpo como veio (`ComoVeio`), e o OpenAPI o descreve pelo modelo.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Any

from fastapi import Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, GetCoreSchemaHandler, ValidationError
from pydantic_core import CoreSchema, core_schema

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.danfe.fora_do_laco import Gerador
from app.tributario.regimes import ErroDeEntrada

#: Até quantos itens a conta fica na thread. A medida está em `docs/DECISOES.md` (01/01/2027).
ITENS_NA_THREAD = 20
VAGAS = 2
#: Somado à espera por vaga, fica abaixo de `db_idle_tx_timeout_ms`: a requisição segura a conexão do banco.
PRAZO_S = 60.0

#: Pedido em JSON -> resposta em JSON. De módulo: o filho a importa pelo nome.
Conta = Callable[[bytes], bytes]


class ComoVeio:
    """`Annotated[Any, Body(), ComoVeio(Modelo)]`: a rota não valida, e o OpenAPI mostra o modelo."""

    def __init__(self, modelo: type[BaseModel]) -> None:
        self._modelo = modelo

    def __get_pydantic_core_schema__(
        self, _origem: object, gerador: GetCoreSchemaHandler
    ) -> CoreSchema:
        # O FastAPI valida o JSON já lido (o lado `python`); o esquema publicado sai do lado `json`.
        return core_schema.json_or_python_schema(
            json_schema=gerador.generate_schema(self._modelo),
            python_schema=core_schema.any_schema(),
        )


class CorpoInvalido(Exception):
    """O pedido não cabe no modelo: os erros do Pydantic sem o valor recebido, para atravessar o cano."""

    def __init__(self, erros: list[dict[str, Any]]) -> None:
        super().__init__(erros)
        self.erros = erros


def ler[T: BaseModel](modelo: type[T], corpo: bytes) -> T:
    try:
        return modelo.model_validate(json.loads(corpo), from_attributes=True)
    except ValidationError as exc:
        raise CorpoInvalido(
            [{"type": e["type"], "loc": ("body", *e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        ) from exc


class Calculadora(Gerador):
    modulos = ("app.api.v1.tributario_devolucao", "app.api.v1.tributario_venda")
    trabalho = "o cálculo"

    def _passou_do_prazo(self) -> Exception:
        return self._sem_vaga()


@lru_cache(maxsize=1)
def _calculadora() -> Calculadora:
    return Calculadora(VAGAS, PRAZO_S, ocupado=CodigoErro.CALCULO_OCUPADO)


async def no_processo(conta: Conta, corpo: bytes, /) -> bytes:
    return await _calculadora().gerar(conta, corpo)


#: Por onde vai o pedido grande. A suíte troca por uma thread, para a cobertura valer; o processo tem teste próprio.
executar: Callable[[Conta, bytes], Awaitable[bytes]] = no_processo


async def responder(conta: Conta, request: Request, pedido: Any) -> Response:
    """`pedido` é o corpo já lido, só para contar os itens: quem o valida é a `conta`."""
    if not isinstance(
        pedido, dict
    ):  # nem objeto, nem JSON: o FastAPI entrega o corpo cru do que não veio como JSON
        erro = {"type": "dict_type", "loc": ("body",), "msg": "Input should be a valid dictionary"}
        raise RequestValidationError([erro])
    itens = pedido.get("itens")
    grande = isinstance(itens, list) and len(itens) > ITENS_NA_THREAD
    try:
        corpo = await (executar if grande else asyncio.to_thread)(conta, await request.body())
    except CorpoInvalido as exc:
        raise RequestValidationError(exc.erros) from exc
    except ErroDeEntrada as exc:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc), motivo=exc.motivo
        ) from exc
    return Response(corpo, media_type="application/json")


def encerrar() -> None:
    """Como `fora_do_laco.encerrar`: o próximo pedido grande cria outros filhos."""
    if _calculadora.cache_info().currsize:
        _calculadora().encerrar()
        _calculadora.cache_clear()
