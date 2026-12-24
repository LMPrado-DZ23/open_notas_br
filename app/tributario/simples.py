"""Simples Nacional: alíquota efetiva pelas faixas dos Anexos I a V da LC 123/2006.

Fonte: `sources/oficiais/lc123/simples-anexos-I-a-V.json` (extraído do texto legal, sha256 no manifesto).

A fórmula é a do **art. 18 §1º-A da LC 123**:

    aliquota efetiva = (RBT12 x aliquota nominal - valor a deduzir) / RBT12

`RBT12` e `valor a deduzir` estão em **reais**; a alíquota nominal da tabela está em **percentual** (`7.30`
significa 7,30%). Por isso a conta usa `aliquota nominal / 100` antes de subtrair reais de reais. A versão
anterior deste módulo multiplicava a RBT12 pelo percentual cru e subtraía a dedução em reais: no Anexo I,
faixa 2, RBT12 300.000, devolvia 7,2802% em vez de **5,32%**.

O que este módulo **não** faz:

- não escolhe o anexo (I a V) no lugar do contribuinte: anexo depende da atividade, e atividade é fato, não
  dedução. Quem chama informa;
- não valida se a empresa pode optar pelo Simples (LC 123 arts. 16-17, não implementado);
- não reparte o valor por tributo nem confere vigência: isso é `app.tributario.simples_previa`.

Acima do teto do anexo (R$ 4.800.000,00) devolve `ExcedeTeto` em vez de calcular: o valor depende da receita do ano,
que este módulo não tem (veja `simples_regras`).

Erros têm `codigo` estável (o que o cliente compara) e, quando a recusa é por falta de regra, `fonte_faltante`.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

RAIZ = Path(__file__).resolve().parent.parent.parent
ARQUIVO: Final = RAIZ / "sources" / "oficiais" / "lc123" / "simples-anexos-I-a-V.json"
CENTAVO: Final = Decimal("0.01")
PERCENTUAL: Final = Decimal("100")
#: Casas da alíquota efetiva **exibida** (percentual). O valor devido não usa a exibida: usa a fração exata.
CASAS_EXIBICAO: Final = Decimal("0.0001")
#: Limite técnico de magnitude para valores em reais (não é regra fiscal; ver `dinheiro_de`).
LIMITE_TECNICO: Final = Decimal("1E+15")
ANEXOS: Final = ("I", "II", "III", "IV", "V")


class ErroSimples(ValueError):
    """Base dos erros do Simples: mensagem legível, `codigo` estável e, se houver, a fonte que falta."""

    codigo_padrao = "SIMPLES_ENTRADA_INVALIDA"

    def __init__(
        self, mensagem: str, *, codigo: str | None = None, fonte_faltante: str | None = None
    ) -> None:
        super().__init__(mensagem)
        self.codigo = codigo or self.codigo_padrao
        self.fonte_faltante = fonte_faltante


class SimplesInvalido(ErroSimples):
    """Entrada fora do que a lei define: anexo inexistente, receita negativa, texto no lugar de número."""


class NaoSuportado(ErroSimples):
    """A combinação existe na lei, mas a regra não tem fonte extraída e testada: recusa, nunca zero."""

    codigo_padrao = "SIMPLES_NAO_SUPORTADO"


class DivergenciaDeFontes(NaoSuportado):
    """A lei e a resolução do CGSN trazem números diferentes para a mesma célula: o motor não escolhe um em silêncio."""

    codigo_padrao = "SIMPLES_DIVERGENCIA_LEI_RESOLUCAO"


class ExcedeTeto(NaoSuportado):
    """RBT12 acima do teto do anexo, sem a receita acumulada no ano que decide o cálculo."""

    codigo_padrao = "SIMPLES_ACIMA_DO_TETO"


class SemTabelaVigente(ErroSimples):
    """Competência fora da janela de vigência das tabelas carregadas."""

    codigo_padrao = "SIMPLES_COMPETENCIA_SEM_TABELA"


@dataclass(frozen=True, slots=True)
class Faixa:
    numero: int
    de: Decimal
    ate: Decimal
    aliquota_nominal: Decimal
    valor_a_deduzir: Decimal
    texto_original: tuple[str, ...] = ()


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
    formula: str = "(RBT12 x aliquota nominal / 100 - valor a deduzir) / RBT12 x 100"


def montar_faixas(itens: list[dict[str, Any]]) -> tuple[Faixa, ...]:
    """Faixas de alíquota no formato dos JSON extraídos (LC 123 até 2026; LC 214 de 2027 em diante)."""
    return tuple(
        Faixa(
            numero=int(item["faixa"]),
            de=Decimal(item["receita_bruta_12m_de"]),
            ate=Decimal(item["receita_bruta_12m_ate"]),
            aliquota_nominal=Decimal(item["aliquota_nominal_percentual"]),
            valor_a_deduzir=Decimal(item["valor_a_deduzir"]),
            texto_original=tuple(item["texto_original"]),
        )
        for item in itens
    )


@lru_cache(maxsize=1)
def _anexos() -> dict[str, tuple[Faixa, ...]]:
    bruto = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    return {
        identificador: montar_faixas(dados["faixas"])
        for identificador, dados in bruto["anexos"].items()
    }


def anexos() -> tuple[str, ...]:
    return tuple(sorted(_anexos(), key=ANEXOS.index))


def faixas(anexo: str) -> tuple[Faixa, ...]:
    try:
        return _anexos()[anexo.upper()]
    except KeyError:
        raise SimplesInvalido(
            f"anexo inexistente: {anexo!r} (temos {list(ANEXOS)})",
            codigo="SIMPLES_ANEXO_INEXISTENTE",
        ) from None


def decimal_de(valor: Decimal | str | int, *, rotulo: str) -> Decimal:
    """Converte a entrada em `Decimal` finito. Float é recusado: dinheiro não passa por binário."""
    if isinstance(valor, bool):
        raise SimplesInvalido(f"{rotulo} não aceita booleano")
    if isinstance(valor, Decimal):
        convertido = valor
    elif isinstance(valor, int | str):
        try:
            convertido = Decimal(str(valor).replace(",", "."))
        except InvalidOperation as exc:
            raise SimplesInvalido(f"{rotulo} não é número: {valor!r}") from exc
    else:
        raise SimplesInvalido(f"{rotulo} precisa ser Decimal, int ou str")
    if not convertido.is_finite():
        raise SimplesInvalido(f"{rotulo} precisa ser finito: {valor!r}")
    return convertido


def dinheiro_de(valor: Decimal | str | int, *, rotulo: str) -> Decimal:
    """Valor em reais: `Decimal` finito, abaixo do limite técnico e sem fração de centavo.

    O limite não é regra fiscal: acima dele as contas em `Decimal` (28 dígitos) deixariam de ser exatas e
    `quantize` estouraria `InvalidOperation` (o pedido virava 500). Recusar é melhor que arredondar calado.
    """
    convertido = decimal_de(valor, rotulo=rotulo)
    if abs(convertido) >= LIMITE_TECNICO:
        raise SimplesInvalido(
            f"{rotulo} fora do limite técnico (menor que {LIMITE_TECNICO:,.0f} em módulo): {valor!r}"
        )
    if convertido != convertido.quantize(CENTAVO):
        raise SimplesInvalido(f"{rotulo} tem fração de centavo: {valor!r}")
    return convertido


def faixa_de(
    anexo: str, rbt12: Decimal | str | int, tabela: tuple[Faixa, ...] | None = None
) -> Faixa:
    """Faixa em que a receita cai. Teto do anexo gera `ExcedeTeto`.

    `tabela` é a do anexo na vigência da competência; sem ela, a da LC 123 até 2026 (Anexos I a V deste módulo).
    """
    receita = dinheiro_de(rbt12, rotulo="RBT12")
    if receita < 0:
        raise SimplesInvalido(f"RBT12 não pode ser negativa: {receita}")
    if tabela is None:
        tabela = faixas(anexo)
    if not tabela:
        # Tabela vazia não é "a da LC 123": é dado de vigência sem faixas, recusado com código.
        raise SemTabelaVigente(
            f"tabela de faixas vazia para o anexo {anexo.upper()}",
            codigo="SIMPLES_TABELA_VAZIA",
            fonte_faltante=f"faixas de alíquota do anexo {anexo.upper()} na vigência da competência",
        )
    for faixa in tabela:
        if faixa.de <= receita <= faixa.ate:
            return faixa
    ultima = tabela[-1]
    raise ExcedeTeto(
        f"não suportado: RBT12 {receita} acima do teto do anexo {anexo.upper()} ({ultima.ate}); o valor depende "
        "da receita acumulada no ano (LC 123/2006, art. 18; Res. CGSN 140/2018, art. 22, §5º)",
        fonte_faltante="receita_acumulada_ano e sublimite_estadual, que decidem o excesso (Res. CGSN 140/2018, arts. 22, §5º, e 24)",
    )


def aliquota_efetiva_fracao(faixa: Faixa, rbt12: Decimal | Fraction) -> Fraction:
    """A fórmula como **fração exata**, em percentual: `(RBT12 x nominal - 100 x dedução) / RBT12`.

    Numerador e denominador ficam inteiros até o fim. Dividir antes, em `Decimal` de 28 dígitos, truncava a
    taxa e derrubava o meio centavo: Anexo I, RBT12 203.730, mês 101.865 dava 4.466,14 em vez de 4.466,15.
    """
    if rbt12 == 0:
        # Sem receita não há denominador: alíquota efetiva indefinida, e devolver 0 esconderia a divisão.
        raise SimplesInvalido("RBT12 zero: a alíquota efetiva é indefinida (divisão por zero)")
    receita = Fraction(rbt12)
    return (
        receita * Fraction(faixa.aliquota_nominal) - 100 * Fraction(faixa.valor_a_deduzir)
    ) / receita


def decimal_da_fracao(valor: Fraction) -> Decimal:
    """Representação `Decimal` da fração, **só para exibir** (28 dígitos); nenhuma conta usa este valor."""
    return Decimal(valor.numerator) / Decimal(valor.denominator)


def arredondar(valor: Fraction, casas: int) -> Decimal:
    """`ROUND_HALF_UP` direto sobre a fração exata, sem passar por divisão de 28 dígitos.

    Só recebe valor não negativo (receita e alíquota efetiva validadas antes), por isso `floor(x + 1/2)`.
    """
    escala = 10**casas
    return Decimal(math.floor(valor * escala + Fraction(1, 2))).scaleb(-casas)


def arredondar_centavo(valor: Fraction) -> Decimal:
    """O único arredondamento do dinheiro: ao centavo, metade para cima."""
    return arredondar(valor, 2)


def efetiva_exibida(valor: Fraction) -> Decimal:
    """Alíquota efetiva com 4 casas, metade para cima: só exibição."""
    return arredondar(valor, 4)


def aliquota_efetiva(anexo: str, rbt12: Decimal | str | int) -> ResultadoSimples:
    """Aplica a fórmula do art. 18 §1º-A e devolve a memória (percentual exibido com 4 casas)."""
    receita = dinheiro_de(rbt12, rotulo="RBT12")
    faixa = faixa_de(anexo, receita)
    efetiva = efetiva_exibida(aliquota_efetiva_fracao(faixa, receita))
    return ResultadoSimples(
        anexo=anexo.upper(),
        rbt12=receita,
        faixa=faixa.numero,
        aliquota_nominal=faixa.aliquota_nominal,
        valor_a_deduzir=faixa.valor_a_deduzir,
        aliquota_efetiva=efetiva,
    )


def valor_devido_exato(faixa: Faixa, rbt12: Decimal, receita_mes: Decimal) -> Decimal:
    """`receita do mes x aliquota efetiva / 100` em fração exata; um único arredondamento, no centavo."""
    return arredondar_centavo(Fraction(receita_mes) * aliquota_efetiva_fracao(faixa, rbt12) / 100)


def valor_devido(
    anexo: str, rbt12: Decimal | str | int, receita_mes: Decimal | str | int
) -> Decimal:
    """Tributo do mês em reais com 2 casas (ROUND_HALF_UP), sem arredondar a alíquota antes."""
    mensal = dinheiro_de(receita_mes, rotulo="receita do mês")
    if mensal < 0:
        raise SimplesInvalido(f"receita do mês não pode ser negativa: {mensal}")
    receita = dinheiro_de(rbt12, rotulo="RBT12")
    return valor_devido_exato(faixa_de(anexo, receita), receita, mensal)


__all__ = [
    "ANEXOS",
    "CASAS_EXIBICAO",
    "CENTAVO",
    "LIMITE_TECNICO",
    "DivergenciaDeFontes",
    "ErroSimples",
    "ExcedeTeto",
    "Faixa",
    "NaoSuportado",
    "ResultadoSimples",
    "SemTabelaVigente",
    "SimplesInvalido",
    "aliquota_efetiva",
    "aliquota_efetiva_fracao",
    "anexos",
    "arredondar",
    "arredondar_centavo",
    "decimal_da_fracao",
    "decimal_de",
    "dinheiro_de",
    "efetiva_exibida",
    "faixa_de",
    "faixas",
    "montar_faixas",
    "valor_devido",
    "valor_devido_exato",
]
