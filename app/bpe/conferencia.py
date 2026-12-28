"""Peças comuns da conferência do pedido do BP-e (normal, TM e TA): o coletor de divergências, a conferência de
município e as contas exatas.

Cada conferência anota a divergência com a regra que a recusa e segue, para o cliente corrigir tudo de uma vez; o
`levantar` devolve o primeiro código na ordem da conferência (capacidade, leiaute, tributo, total). O pedido nunca é
corrigido, só recusado.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from app.contrato_v2.tipos import arredonda_par
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.danfse.localidades import municipio

MILHAO = Decimal(1_000_000)
MUNICIPIO_EXTERIOR = "9999999"


@dataclass(slots=True)
class Coletor:
    itens: dict[CodigoErro, list[dict[str, object]]] = field(default_factory=dict)

    def add(self, codigo: CodigoErro, **detalhe: object) -> None:
        self.itens.setdefault(codigo, []).append(detalhe)

    def levantar(self) -> None:
        for codigo in (
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            CodigoErro.REGRA_LEIAUTE,
            CodigoErro.TRIBUTO_INCONSISTENTE,
            CodigoErro.TOTAL_DIVERGENTE,
        ):
            if codigo in self.itens:
                detalhes = self.itens[codigo]
                raise ErroDeCliente(
                    codigo,
                    detalhe=f"{len(detalhes)} divergência(s); veja `detalhes`",
                    detalhes=detalhes,
                )

    def regra(self, campo: str, regra: str, **extra: object) -> None:
        self.add(CodigoErro.REGRA_LEIAUTE, campo=campo, regra=regra, **extra)


def municipio_confere(
    erros: Coletor, campo: str, codigo: str, uf: str, regras: tuple[str, str, str]
) -> None:
    """Município existe no IBGE e é da UF; no exterior ("EX"), só 9999999 (regras: existe, UF, exterior)."""
    existe, da_uf, exterior = regras
    if uf == "EX":
        if codigo != MUNICIPIO_EXTERIOR:
            erros.regra(campo, exterior, recebido=codigo)
        return
    achado = municipio(codigo)
    if achado is None:
        erros.regra(campo, existe, recebido=codigo)
    elif achado[1] != uf:
        erros.regra(campo, da_uf, recebido=f"{codigo}/{uf}")


def aritmetica(
    erros: Coletor, grupo: str, base: int | None, ppm: int | None, valor: int | None, regra: str
) -> None:
    if base is None or ppm is None or valor is None:
        return
    esperado = arredonda_par(Decimal(base) * ppm / MILHAO)
    if valor != esperado:
        erros.add(
            CodigoErro.TRIBUTO_INCONSISTENTE,
            grupo=grupo,
            esperado=esperado,
            recebido=valor,
            regra=f"NBR 5891 (nbr5891-half-even-v1); {regra}",
        )


def total(erros: Coletor, tag: str, esperado: int, recebido: int | None, regra: str) -> None:
    if esperado != recebido:
        erros.add(
            CodigoErro.TOTAL_DIVERGENTE, tag=tag, esperado=esperado, recebido=recebido, regra=regra
        )


__all__ = [
    "MILHAO",
    "MUNICIPIO_EXTERIOR",
    "Coletor",
    "aritmetica",
    "municipio_confere",
    "total",
]
