"""Simples Nacional: alíquota efetiva pelas faixas dos Anexos I a V da LC 123/2006.

Fonte: `sources/oficiais/lc123/simples-anexos-I-a-V.json` (extraído do texto legal, sha256 no manifesto).

A fórmula é a do **art. 18 §1º-A da LC 123**:

    aliquota efetiva = (RBT12 x aliquota nominal - valor a deduzir) / RBT12

Onde `RBT12` é a receita bruta acumulada dos 12 meses anteriores. O que este módulo **não** faz:

- não escolhe o anexo (I a V) no lugar do contribuinte: anexo depende da atividade, e atividade é fato, não
  dedução. Quem chama informa;
- não valida se a empresa pode optar pelo Simples (isso depende de débitos, atividade e parcelas do objeto
  social — regra da LC 123 arts. 16-17, não implementada);
- não aplica a partilha por tributo (percentuais não extraídos, de propósito: sem eles não há repartição).

Além do teto do anexo (R$ 4.800.000,00), a LC 123 manda tratar o excesso com as regras dos §§1º-A a 1º-B do
art. 18 — fora do Simples quando passa de 20%. Este módulo devolve `ExcedeTeto` em vez de calcular: a regra do
excesso não foi implementada ainda, e inventá-la seria pior.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from typing import Final

RAIZ = Path(__file__).resolve().parent.parent.parent
ARQUIVO: Final = RAIZ / "sources" / "oficiais" / "lc123" / "simples-anexos-I-a-V.json"
CENTAVO: Final = Decimal("0.01")
PERCENTUAL: Final = Decimal("100")
ANEXOS: Final = ("I", "II", "III", "IV", "V")


class SimplesInvalido(ValueError):
    """Entrada fora do que a lei define: anexo inexistente, receita negativa, texto no lugar de número."""


class ExcedeTeto(SimplesInvalido):
    """RBT12 acima do teto do anexo: o tratamento do excesso (art. 18 §§1º-A a 1º-B) não está implementado."""


@dataclass(frozen=True, slots=True)
class Faixa:
    numero: int
    de: Decimal
    ate: Decimal
    aliquota_nominal: Decimal
    valor_a_deduzir: Decimal


@dataclass(frozen=True, slots=True)
class ResultadoSimples:
    """Memória do cálculo: faixa, alíquotas e valor, com a fórmula e a fonte declaradas."""

    anexo: str
    rbt12: Decimal
    faixa: int
    aliquota_nominal: Decimal
    valor_a_deduzir: Decimal
    aliquota_efetiva: Decimal
    fonte: str = "LC 123/2006, art. 18 §1º-A e Anexos I a V"
    formula: str = "(RBT12 x aliquota nominal - valor a deduzir) / RBT12"


@lru_cache(maxsize=1)
def _anexos() -> dict[str, tuple[Faixa, ...]]:
    bruto = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    resultado: dict[str, tuple[Faixa, ...]] = {}
    for identificador, dados in bruto["anexos"].items():
        faixas = tuple(
            Faixa(
                numero=int(item["faixa"]),
                de=Decimal(item["receita_bruta_12m_de"]),
                ate=Decimal(item["receita_bruta_12m_ate"]),
                aliquota_nominal=Decimal(item["aliquota_nominal_percentual"]),
                valor_a_deduzir=Decimal(item["valor_a_deduzir"]),
            )
            for item in dados["faixas"]
        )
        resultado[identificador] = faixas
    return resultado


def anexos() -> tuple[str, ...]:
    return tuple(sorted(_anexos(), key=ANEXOS.index))


def faixas(anexo: str) -> tuple[Faixa, ...]:
    try:
        return _anexos()[anexo.upper()]
    except KeyError:
        raise SimplesInvalido(f"anexo inexistente: {anexo!r} (temos {list(ANEXOS)})") from None


def _decimal(valor: Decimal | str | int, *, rotulo: str) -> Decimal:
    if isinstance(valor, bool):
        raise SimplesInvalido(f"{rotulo} não aceita booleano")
    if isinstance(valor, Decimal):
        convertido = valor
    elif isinstance(valor, int | str):
        try:
            convertido = Decimal(str(valor).replace(",", "."))
        except Exception as exc:
            raise SimplesInvalido(f"{rotulo} não é número: {valor!r}") from exc
    else:
        raise SimplesInvalido(f"{rotulo} precisa ser Decimal, int ou str")
    if not convertido.is_finite():
        raise SimplesInvalido(f"{rotulo} precisa ser finito: {valor!r}")
    return convertido


def faixa_de(anexo: str, rbt12: Decimal | str | int) -> Faixa:
    """Faixa em que a receita cai. Teto do anexo gera `ExcedeTeto` (tratamento do excesso não implementado)."""
    receita = _decimal(rbt12, rotulo="RBT12")
    if receita < 0:
        raise SimplesInvalido(f"RBT12 não pode ser negativa: {receita}")
    tabela = faixas(anexo)
    for faixa in tabela:
        if faixa.de <= receita <= faixa.ate:
            return faixa
    ultima = tabela[-1]
    raise ExcedeTeto(
        f"RBT12 {receita} acima do teto do anexo {anexo.upper()} ({ultima.ate}); o tratamento do excesso "
        "do art. 18 §§1º-A a 1º-B da LC 123 não está implementado"
    )


def aliquota_efetiva(anexo: str, rbt12: Decimal | str | int) -> ResultadoSimples:
    """Aplica a fórmula do art. 18 §1º-A e devolve a memória (percentual com 4 casas, como a lei usa)."""
    receita = _decimal(rbt12, rotulo="RBT12")
    faixa = faixa_de(anexo, receita)
    if receita == 0:
        # Sem receita não há denominador: alíquota efetiva indefinida, e devolver 0 esconderia a divisão.
        raise SimplesInvalido("RBT12 zero: a alíquota efetiva é indefinida (divisão por zero)")

    efetiva = ((receita * faixa.aliquota_nominal - faixa.valor_a_deduzir) / receita).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )
    return ResultadoSimples(
        anexo=anexo.upper(),
        rbt12=receita,
        faixa=faixa.numero,
        aliquota_nominal=faixa.aliquota_nominal,
        valor_a_deduzir=faixa.valor_a_deduzir,
        aliquota_efetiva=efetiva,
    )


def valor_devido(
    anexo: str, rbt12: Decimal | str | int, receita_mes: Decimal | str | int
) -> Decimal:
    """Tributo do mês: `receita do mes x aliquota efetiva`, em reais com 2 casas."""
    mensal = _decimal(receita_mes, rotulo="receita do mês")
    if mensal < 0:
        raise SimplesInvalido(f"receita do mês não pode ser negativa: {mensal}")
    resultado = aliquota_efetiva(anexo, rbt12)
    return (mensal * resultado.aliquota_efetiva / PERCENTUAL).quantize(
        CENTAVO, rounding=ROUND_HALF_UP
    )


__all__ = [
    "ANEXOS",
    "CENTAVO",
    "ExcedeTeto",
    "Faixa",
    "ResultadoSimples",
    "SimplesInvalido",
    "aliquota_efetiva",
    "anexos",
    "faixa_de",
    "faixas",
    "valor_devido",
]
