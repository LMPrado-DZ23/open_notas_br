"""Tipos de unidade dos pedidos (ONB-011): o sufixo do campo diz a unidade.

`_cents` = centavos (inteiro), `_ppm` = partes por milhão (1 % = 10 000), `_dec` = texto decimal. `Estrito` recusa campo
desconhecido. Ficam aqui, fora de `app.contrato_v2.grupos`, para que os grupos comuns do IBS/CBS (`app.rtc.grupos`)
os usem sem importar a NF-e; `app.contrato_v2.grupos` continua a reexportá-los com os mesmos nomes. O arredondamento do
contrato (`arredonda_par`) mora aqui pelo mesmo motivo: o pedido da NF-e usa as regras de `app.rtc`.

`_cents` e `_ppm` só aceitam inteiro JSON. O Pydantic lê `"100.00"` como 100, e o valor em reais sairia cem vezes menor.
`lendo_texto` volta à leitura antiga só para achar ou reler o que já foi gravado (`app.contrato_v2.repeticao`).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidatorFunctionWrapHandler, WrapValidator
from pydantic_core import PydanticCustomError

MILHAO = 1_000_000
MENSAGEM_SO_INTEIRO = "valor em _cents ou _ppm é inteiro JSON, sem aspas nem casas decimais"


class InteiroDeTexto(int):
    """Valor que o pedido não trouxe como inteiro JSON, lido como antes e marcado para `exigir_inteiros`."""


#: `None`: só inteiro. `InteiroDeTexto` marca o valor convertido; `int` só o converte.
_leitura: ContextVar[type[int] | None] = ContextVar("leitura_de_texto", default=None)


@contextmanager
def lendo_texto(como: type[int] = int) -> Iterator[None]:
    """Dentro do bloco, texto e número com casas valem o inteiro que valiam antes. Só para dado já gravado."""
    anterior = _leitura.get()
    _leitura.set(como)
    try:
        yield
    finally:
        _leitura.set(anterior)


def encerrar_leitura_de_texto() -> None:
    """Daqui até o fim do bloco de `lendo_texto`, só inteiro: o pedido já se mostrou novo."""
    _leitura.set(None)


def _so_inteiro(valor: Any, validar: ValidatorFunctionWrapHandler) -> Any:
    if type(valor) is int:
        return validar(valor)
    como = _leitura.get()
    if como is None:
        raise PydanticCustomError("int_type", MENSAGEM_SO_INTEIRO)
    return como(validar(valor))


#: Para o campo com limites próprios: `Annotated[int, Field(...), SO_INTEIRO]`. `int` puro voltaria a ler texto.
SO_INTEIRO = WrapValidator(_so_inteiro)
Centavos = Annotated[int, Field(ge=0, le=10**15), SO_INTEIRO]
Ppm = Annotated[int, Field(ge=0, le=MILHAO), SO_INTEIRO]
#: MVA pode passar de 100 % (ONB-013, item 1: até 10 000 000 ppm).
PpmMva = Annotated[int, Field(ge=0, le=10 * MILHAO), SO_INTEIRO]
Decimal_ = Annotated[str, Field(pattern=r"^[0-9]{1,15}(\.[0-9]{1,10})?$")]
Codigo = Annotated[str, Field(min_length=1, max_length=60)]
Texto = Annotated[str, Field(min_length=1, max_length=2000)]


class Estrito(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VTotTribIn(Estrito):
    """Valor aproximado dos tributos por ente (Lei 12.741/2012): quem calcula é o cliente."""

    vTotTribFed_cents: Centavos
    vTotTribEst_cents: Centavos
    vTotTribMun_cents: Centavos


def arredonda_par(valor: Decimal) -> int:
    """ABNT NBR 5891: arredondamento para o inteiro mais próximo, empate para o par."""
    return int(valor.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


#: Diferença aceita entre `vProd` e `qCom x vUnCom`: MOC 7.0, Anexo I, I11-10 (629), p. 93, nota (*4), p. 140.
TOLERANCIA_DO_PRODUTO = 1


def produto_confere(informado: int, exato: Decimal) -> bool:
    """`informado` (centavos) está a até 1 centavo de `exato` arredondado a 2 casas.

    O MOC não diz se o meio centavo sobe ou vai ao par. Só passa o que fica na tolerância dos dois modos: de 14,985 passam
    14,98 e 14,99, e não 14,97 (longe de 14,99) nem 15,00 (longe de 14,98).
    """
    return all(
        abs(informado - int(exato.quantize(Decimal(1), rounding=modo))) <= TOLERANCIA_DO_PRODUTO
        for modo in (ROUND_HALF_EVEN, ROUND_HALF_UP)
    )


__all__ = [
    "MENSAGEM_SO_INTEIRO",
    "MILHAO",
    "Centavos",
    "Codigo",
    "Decimal_",
    "Estrito",
    "InteiroDeTexto",
    "Ppm",
    "PpmMva",
    "Texto",
    "VTotTribIn",
    "arredonda_par",
    "encerrar_leitura_de_texto",
    "lendo_texto",
]
