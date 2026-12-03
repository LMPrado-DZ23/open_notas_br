"""Simulação de documento: pré-visualização de valores **antes** de emitir.

O DZ23 mostra o total ao usuário antes de ele confirmar a nota. Isso exige aritmética com memória, não um número
solto — se o cliente discordar do valor, ele precisa ver de onde veio.

Três regras que este módulo respeita:

1. **alíquota vem do chamador**, nunca daqui: alíquota é legislação estadual/municipal por produto e benefício, e
   inventá-la violaria a regra A4. O que o motor garante é a **aritmética** e a **memória**;
2. **quantidade x valor unitário** é calculado com `Decimal` e arredondado em 2 casas por item — o total do
   documento é a soma dos itens já arredondados, como na nota real;
3. **mesma regra de arredondamento da emissão** (`calculo.calcular`, ADR-009), para a prévia não divergir do
   documento emitido por um centavo.

Limite de itens: 990 é **limite operacional deste módulo**, não do leiaute. Serve para a simulação não virar
ferramenta de carga; documento real com mais itens continua sendo assunto da emissão.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.tributario.calculo import (
    CENTAVO,
    CalculoInvalido,
    MemoriaDeCalculo,
    Tributo,
    calcular,
    somar,
)

MAXIMO_ITENS = 990


@dataclass(frozen=True, slots=True)
class ItemSimulado:
    """Um item da prévia: quantidade, valor unitário, base e os tributos calculados sobre ela."""

    descricao: str | None
    quantidade: Decimal
    valor_unitario: Decimal
    valor_total: Decimal
    base: Decimal
    tributos: tuple[MemoriaDeCalculo, ...]

    @property
    def total_tributos(self) -> Decimal:
        return somar(*self.tributos) if self.tributos else Decimal("0.00")


@dataclass(frozen=True, slots=True)
class Simulacao:
    itens: tuple[ItemSimulado, ...]
    valor_produtos: Decimal
    total_tributos: Decimal
    total_documento: Decimal

    @property
    def memoria(self) -> dict[str, str]:
        """Resumo do critério aplicado — é o que a tela mostra ao lado do total."""
        return {
            "casas": "2",
            "modo": "ROUND_HALF_UP",
            "arredondamento": "ADR-009 (decisão do projeto; o leiaute fixa as casas, não o modo)",
            "base_dos_tributos": "valor total de cada item, salvo base informada",
        }


@dataclass(frozen=True, slots=True)
class RegraTributo:
    """Tributo e alíquota **informados pelo chamador** (percentual)."""

    tributo: Tributo
    aliquota: Decimal


def _quantidade(valor: Decimal, *, rotulo: str) -> Decimal:
    if valor <= 0:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe=f"{rotulo} precisa ser maior que zero"
        )
    return valor


def simular(
    *,
    itens: list[dict[str, object]],
    regras: list[RegraTributo],
) -> Simulacao:
    """Calcula a prévia item a item e os totais.

    `itens` traz `quantidade`, `valor_unitario`, `base` opcional e `descricao` opcional. A base padrão é o valor
    total do item (quantidade x valor unitário).
    """
    if not itens:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe="a simulação precisa de ao menos um item"
        )
    if len(itens) > MAXIMO_ITENS:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"a simulação aceita no máximo {MAXIMO_ITENS} itens (recebidos {len(itens)})",
        )
    if not regras:
        # Sem tributo não há simulação útil: o total seria igual ao valor dos produtos e a tela mentiria por
        # omissão. Melhor dizer que falta a regra.
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="informe ao menos um tributo com alíquota: o motor não define alíquota por conta própria",
        )

    simulados: list[ItemSimulado] = []
    for indice, bruto in enumerate(itens, start=1):
        quantidade = _quantidade(
            _decimal(bruto.get("quantidade"), rotulo=f"quantidade do item {indice}"),
            rotulo=f"quantidade do item {indice}",
        )
        unitario = _decimal(bruto.get("valor_unitario"), rotulo=f"valor unitário do item {indice}")
        if unitario < 0:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe=f"valor unitário do item {indice} não pode ser negativo",
            )
        total = (quantidade * unitario).quantize(CENTAVO, rounding=ROUND_HALF_UP)
        base = (
            _decimal(bruto["base"], rotulo=f"base do item {indice}")
            if bruto.get("base") is not None
            else total
        )
        if base < 0:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO, detalhe=f"base do item {indice} não pode ser negativa"
            )

        try:
            memorias = tuple(
                calcular(tributo=regra.tributo, base=base, aliquota=regra.aliquota)
                for regra in regras
            )
        except CalculoInvalido as exc:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO, detalhe=f"item {indice}: {exc}"
            ) from exc

        simulados.append(
            ItemSimulado(
                descricao=str(bruto["descricao"]) if bruto.get("descricao") is not None else None,
                quantidade=quantidade,
                valor_unitario=unitario,
                valor_total=total,
                base=base,
                tributos=memorias,
            )
        )

    valor_produtos = sum((item.valor_total for item in simulados), Decimal("0.00")).quantize(
        CENTAVO, rounding=ROUND_HALF_UP
    )
    total_tributos = sum((item.total_tributos for item in simulados), Decimal("0.00")).quantize(
        CENTAVO, rounding=ROUND_HALF_UP
    )
    return Simulacao(
        itens=tuple(simulados),
        valor_produtos=valor_produtos,
        total_tributos=total_tributos,
        total_documento=(valor_produtos + total_tributos).quantize(CENTAVO, rounding=ROUND_HALF_UP),
    )


def _decimal(valor: object, *, rotulo: str) -> Decimal:
    if valor is None:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=f"falta {rotulo}")
    if isinstance(valor, Decimal):
        convertido = valor
    elif isinstance(valor, int | str):
        try:
            convertido = Decimal(str(valor).replace(",", "."))
        except Exception as exc:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO, detalhe=f"{rotulo} não é número: {valor!r}"
            ) from exc
    else:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"{rotulo} precisa ser número decimal; recebido {type(valor).__name__}",
        )
    if not convertido.is_finite():
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=f"{rotulo} precisa ser finito")
    return convertido


__all__ = [
    "MAXIMO_ITENS",
    "ItemSimulado",
    "RegraTributo",
    "Simulacao",
    "simular",
]
