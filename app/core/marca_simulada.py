"""A resposta sobre documento emitido em simulação diz `simulada: true`, qualquer que seja a rota do `/v1` (ONB-070).

Quem sabe a natureza do documento é o registro dele. `app.contrato_v2.marca_simulada` lê o registro na autenticação da
requisição e guarda aqui as chaves e faturas simuladas; o modelo de resposta com `Marcada` (ou `SobreDocumento`) consulta
este conjunto ao ser serializado. Nenhuma rota decide a marca, e o documento real sai como sempre saiu.

Rota nova do `/v1` cujo modelo identifica um documento por `chave` ou `invoice_id` herda uma das duas classes: o
inventário de `tests/test_marca_simulada.py` reprova a que não herdar.
"""

from __future__ import annotations

from collections.abc import Iterable
from contextvars import ContextVar
from typing import Any

from pydantic import (
    BaseModel,
    Field,
    GetJsonSchemaHandler,
    SerializerFunctionWrapHandler,
    model_serializer,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema

_SIMULADOS: ContextVar[frozenset[str]] = ContextVar("documentos_simulados", default=frozenset())


def definir(identificadores: Iterable[str]) -> None:
    """Os documentos simulados da requisição que começa: o que outra deixou no contexto não vale."""
    _SIMULADOS.set(frozenset(identificadores))


def acrescentar(identificadores: Iterable[str]) -> None:
    _SIMULADOS.set(_SIMULADOS.get().union(identificadores))


def simulado(identificador: object) -> bool:
    """`identificador`: a chave de acesso ou o id da fatura."""
    return identificador is not None and str(identificador) in _SIMULADOS.get()


def algum() -> bool:
    """A requisição trata de documento simulado (vale para a resposta de erro, que não traz o identificador)."""
    return bool(_SIMULADOS.get())


class Marcada(BaseModel):
    """Para o modelo que já tem `simulada` obrigatório: a marca só muda o valor quando o documento é simulado."""

    @model_serializer(mode="wrap")
    def _com_a_marca(self, serializar: SerializerFunctionWrapHandler) -> dict[str, Any]:
        saida: dict[str, Any] = serializar(self)
        if any(simulado(getattr(self, campo, None)) for campo in ("chave", "invoice_id")):
            saida["simulada"] = True
        elif saida.get("simulada") is None:
            saida.pop("simulada", None)
        return saida

    @classmethod
    def __get_pydantic_json_schema__(
        cls, nucleo: CoreSchema, gerar: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        """O esquema do OpenAPI é o dos campos; sem isto, o serializador o trocaria por um objeto livre."""
        return gerar({k: v for k, v in nucleo.items() if k != "serialization"})


class SobreDocumento(Marcada):
    """Resposta que identifica um documento do motor."""

    simulada: bool | None = Field(
        default=None,
        description=(
            "`true` quando o documento foi emitido em simulação: nada foi registrado em autorizador nenhum. Ausente no "
            "documento real"
        ),
    )


__all__ = ["Marcada", "SobreDocumento", "acrescentar", "algum", "definir", "simulado"]
