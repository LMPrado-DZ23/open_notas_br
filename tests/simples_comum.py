"""Montagem de pedidos da apuração do Simples para os testes (dados sintéticos)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from app.tributario.simples_apuracao import ParcelaApurada, ResultadoApuracao
from app.tributario.simples_receita import (
    Apuracao,
    AtividadeSimples,
    Estabelecimento,
    Folha,
    MesAnterior,
    ParcelaReceita,
    Qualificacao,
    TipoQualificacao,
)
from app.tributario.simples_regras import somar_meses

ANTIGA = date(2009, 5, 12)
MUNICIPIOS = {"SP": "3509502", "AC": "1200401", "RR": "1400100", "PE": "2611606", "GO": "5208707"}


def d(valor: object) -> Decimal:
    return Decimal(str(valor))


def folha(total: object) -> Folha:
    zero = d(0)
    return Folha(d(total), zero, zero, zero, zero)


def serie(
    ultimo: str,
    internas: Sequence[object],
    externas: Sequence[object] = (),
    folhas: Sequence[object] = (),
) -> tuple[MesAnterior, ...]:
    """Meses consecutivos terminando em `ultimo`."""
    ano, mes = map(int, ultimo.split("-"))
    primeiro = somar_meses(date(ano, mes, 1), 1 - len(internas))
    return tuple(
        MesAnterior(
            f"{somar_meses(primeiro, i):%Y-%m}",
            d(interna),
            d(externas[i]) if externas else d(0),
            folha(folhas[i]) if folhas else None,
        )
        for i, interna in enumerate(internas)
    )


def q(tributo: str, tipo: str, reducao: object = None) -> Qualificacao:
    return Qualificacao(tributo, TipoQualificacao(tipo), None if reducao is None else d(reducao))


def parcela(atividade: str, receita: object, *quals: Qualificacao, **extras: Any) -> ParcelaReceita:
    return ParcelaReceita(AtividadeSimples(atividade), d(receita), qualificacoes=quals, **extras)


def estabelecimento(
    *parcelas: ParcelaReceita, uf: str = "SP", nome: str = "matriz"
) -> Estabelecimento:
    return Estabelecimento(nome, uf, MUNICIPIOS[uf], parcelas)


def apuracao(
    competencia: str,
    historico: tuple[MesAnterior, ...],
    *locais: Estabelecimento,
    inicio: date = ANTIGA,
    **extras: Any,
) -> Apuracao:
    """Pedido com a receita do mês igual à soma das parcelas (o teste muda quando quer quebrar)."""
    somas = {
        exportacao: sum(
            (p.receita for e in locais for p in e.parcelas if p.exportacao is exportacao), d("0.00")
        )
        for exportacao in (False, True)
    }
    campos: dict[str, Any] = {"receita_interna": somas[False], "receita_externa": somas[True]}
    campos.update(extras)
    return Apuracao(
        competencia=competencia,
        inicio_atividade=inicio,
        estabelecimentos=locais,
        historico=historico,
        **campos,
    )


def valores(apurada: ParcelaApurada) -> dict[str, str]:
    return {t.tributo: str(t.valor) for t in apurada.tributos if t.valor is not None}


def totais(resultado: ResultadoApuracao) -> dict[str, str]:
    return {t.tributo: str(t.devido) for t in resultado.total_por_tributo}
