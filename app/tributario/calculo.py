"""Cálculo de tributo com memória e arredondamento declarado.

Este módulo faz **aritmética**, não regra fiscal: ele recebe base e alíquota e devolve o valor com a memória do
que foi feito. Quem define alíquota é a legislação (estadual, por produto, com benefício), e enquanto a tabela
oficial não estiver em `sources/` o sistema não a inventa (A4) — a alíquota entra como dado do chamador.

Duas decisões que precisam ser explícitas, porque "arredondamento" é onde centavo some:

1. **Duas casas decimais**: é o que o leiaute da NF-e exige nos campos de valor (`vICMS`, `vPIS`…). Isso é
   fonte, não escolha.
2. **Modo de arredondamento**: o leiaute fixa as casas, **não** o modo. Adotamos `ROUND_HALF_UP` (arredondamento
   comercial) por decisão registrada em ADR-009, revisável — e o resultado carrega essa declaração, para que
   ninguém descubra o critério lendo o código-fonte.

Toda função devolve `MemoriaDeCalculo` com base, alíquota, valor, modo e a observação da fonte. Em disputa
fiscal, memória de cálculo vale mais que o número.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import StrEnum
from typing import Final

CENTAVO: Final = Decimal("0.01")
MAXIMO_DECIMAIS_ALIQUOTA: Final = 4

#: Fonte das casas decimais: leiaute da NF-e 4.00 (campos de valor com 2 decimais).
FONTE_CASAS: Final = "leiaute NF-e 4.00 (campos de valor com 2 decimais)"

#: Decisão do projeto (ADR-009), não regra do leiaute: o leiaute não prescreve o modo.
FONTE_MODO: Final = "ADR-009 (decisão do projeto: arredondamento comercial, ROUND_HALF_UP)"


class Tributo(StrEnum):
    """Tributos que o motor sabe calcular aritmeticamente."""

    ICMS = "ICMS"
    ICMS_ST = "ICMS_ST"
    FCP = "FCP"
    DIFAL = "DIFAL"
    IPI = "IPI"
    PIS = "PIS"
    COFINS = "COFINS"
    ISS = "ISS"
    IBS = "IBS"
    CBS = "CBS"
    IS = "IS"


class CalculoInvalido(ValueError):
    """Entrada fora dos limites: base negativa, alíquota absurda, texto no lugar de número."""


@dataclass(frozen=True, slots=True)
class MemoriaDeCalculo:
    """O que foi calculado, com base, alíquota, valor e as regras aplicadas."""

    tributo: Tributo
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    casas: int = 2
    modo: str = "ROUND_HALF_UP"
    fonte_casas: str = FONTE_CASAS
    fonte_modo: str = FONTE_MODO

    @property
    def base_mais_valor(self) -> Decimal:
        return self.base + self.valor


def _decimal(valor: Decimal | str | int, *, rotulo: str) -> Decimal:
    if isinstance(valor, Decimal):
        convertido = valor
    elif isinstance(valor, bool):
        # `bool` é `int` em Python: aceitar `True` como 1 seria surpresa silenciosa.
        raise CalculoInvalido(f"{rotulo} não aceita booleano")
    elif isinstance(valor, int | str):
        try:
            convertido = Decimal(str(valor).replace(",", "."))
        except InvalidOperation as exc:
            raise CalculoInvalido(f"{rotulo} não é número: {valor!r}") from exc
    else:
        raise CalculoInvalido(
            f"{rotulo} precisa ser Decimal, int ou str; recebido {type(valor).__name__}"
        )

    if not convertido.is_finite():
        raise CalculoInvalido(f"{rotulo} precisa ser finito: {valor!r}")
    return convertido


def calcular(
    *, tributo: Tributo, base: Decimal | str | int, aliquota: Decimal | str | int
) -> MemoriaDeCalculo:
    """Aplica a alíquota sobre a base e devolve a memória.

    `aliquota` é percentual: `18` significa 18%. A conversão para fração é explícita aqui, e não no chamador,
    porque alíquota em fração (0,18) e em percentual (18) é a confusão que produz nota 100x errada.
    """
    base_dec = _decimal(base, rotulo="base")
    aliquota_dec = _decimal(aliquota, rotulo="alíquota")

    if base_dec < 0:
        raise CalculoInvalido(f"base não pode ser negativa: {base_dec}")
    if aliquota_dec < 0:
        raise CalculoInvalido(f"alíquota não pode ser negativa: {aliquota_dec}")
    if aliquota_dec > 100:
        raise CalculoInvalido(f"alíquota em percentual não pode passar de 100: {aliquota_dec}")
    expoente = aliquota_dec.as_tuple().exponent
    # `exponent` pode ser `str` para NaN/Inf, já recusados acima; aqui é sempre `int`.
    if isinstance(expoente, int) and -expoente > MAXIMO_DECIMAIS_ALIQUOTA:
        raise CalculoInvalido(
            f"alíquota com mais de {MAXIMO_DECIMAIS_ALIQUOTA} casas: {aliquota_dec}"
        )

    valor = (base_dec * aliquota_dec / Decimal(100)).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    return MemoriaDeCalculo(
        tributo=tributo,
        base=base_dec,
        aliquota=aliquota_dec,
        valor=valor,
    )


def somar(*memorias: MemoriaDeCalculo) -> Decimal:
    """Soma valores já calculados, re-arredondando no fim.

    Somar valores já arredondados e arredondar de novo é o que a nota faz: o total é a soma dos campos, não o
    cálculo sobre a base total. O teste garante que a soma dos campos fecha com o total.
    """
    if not memorias:
        raise CalculoInvalido("nada a somar")
    return sum((memoria.valor for memoria in memorias), Decimal("0.00")).quantize(
        CENTAVO, rounding=ROUND_HALF_UP
    )


__all__ = [
    "CENTAVO",
    "FONTE_CASAS",
    "FONTE_MODO",
    "MAXIMO_DECIMAIS_ALIQUOTA",
    "CalculoInvalido",
    "MemoriaDeCalculo",
    "Tributo",
    "calcular",
    "somar",
]
