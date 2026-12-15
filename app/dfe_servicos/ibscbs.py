"""IBS e CBS do item e do total, como a NFAg e a NFGás os pedem (`TTribNFAg`/`TTribNFGas` e `TIBSCBSTot`).

Os dois leiautes (`nfagTiposBasico_v1.00.xsd` e `nfgasTiposBasico_v1.00.xsd`, PL NT 2026.004 RTC 1.02) usam o mesmo
grupo `IBSCBS` obrigatório por item (CST, cClassTrib, indDoacao e `gIBSCBS` do `DFeTiposBasicos`) e o mesmo
`IBSCBSTot`. Aqui ficam o pedido (tags + sufixo de unidade), a conferência da aritmética (`valor ==
arredonda_par(base x alíquota)`, ABNT NBR 5891), a soma com o sinal do item e a escrita no XML.

Fora desta entrega, recusados com `409 CAPACIDADE_INDISPONIVEL` pelo pedido de cada documento: diferimento,
devolução e redução (`gDif`, `gDevTrib`, `gRed`), tributação regular e de compra governamental (`gTribRegular`,
`gTribCompraGov`), alíquota zero em área incentivada (`gALCZFMCBS`), Simples Nacional (`gTribSN`, PL 1.02) e
estorno de crédito (`gEstornoCred`) — o pedido simplesmente não os aceita.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from lxml import etree
from pydantic import Field

from app.contrato_v2.grupos import Centavos, Estrito, Ppm
from app.contrato_v2.pedido import arredonda_par
from app.core.catalogo_erros import CodigoErro, ErroDeCliente

MILHAO = Decimal(1_000_000)


class IbsUfIn(Estrito):
    pIBSUF_ppm: Ppm
    vIBSUF_cents: Centavos


class IbsMunIn(Estrito):
    pIBSMun_ppm: Ppm
    vIBSMun_cents: Centavos


class CbsIn(Estrito):
    pCBS_ppm: Ppm
    vCBS_cents: Centavos


class GrupoIbsCbsIn(Estrito):
    """`gIBSCBS` sem diferimento, devolução nem redução."""

    vBC_cents: Centavos
    gIBSUF: IbsUfIn
    gIBSMun: IbsMunIn
    vIBS_cents: Centavos
    gCBS: CbsIn


class IbsCbsIn(Estrito):
    """Grupo `IBSCBS` do item. CST e cClassTrib vêm do cliente (ONB-010)."""

    CST: str = Field(pattern=r"^[0-9]{3}$")
    cClassTrib: str = Field(pattern=r"^[0-9]{6}$")
    indDoacao: Literal["1"] | None = None
    gIBSCBS: GrupoIbsCbsIn | None = None


class IbsCbsTotIn(Estrito):
    """`IBSCBSTot` informado (sem diferimento nem devolução: `vDif` e `vDevTrib` saem zerados)."""

    vBCIBSCBS_cents: Centavos
    vIBSUF_cents: Centavos
    vIBSMun_cents: Centavos
    vIBS_cents: Centavos
    vCBS_cents: Centavos


@dataclass(frozen=True, slots=True)
class TotaisIbsCbs:
    vBC: int = 0
    vIBSUF: int = 0
    vIBSMun: int = 0
    vIBS: int = 0
    vCBS: int = 0


@dataclass(slots=True)
class Coletor:
    """Divergências juntas antes de recusar (o cliente corrige tudo de uma vez), na ordem dos códigos."""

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


def calculado(base_cents: int, ppm: int) -> int:
    return arredonda_par(Decimal(base_cents) * ppm / MILHAO)


def aritmetica(
    erros: Coletor,
    item: int,
    grupo: str,
    base: int | None,
    ppm: int | None,
    valor: int | None,
    *,
    regra: str,
) -> None:
    """`valor == arredonda_par(base x alíquota)`; o Anexo I tolera centavos, o contrato exige o exato."""
    if base is None or ppm is None or valor is None:
        return
    esperado = calculado(base, ppm)
    if valor != esperado:
        erros.add(
            CodigoErro.TRIBUTO_INCONSISTENTE,
            item=item,
            grupo=grupo,
            esperado=esperado,
            recebido=valor,
            regra=f"NBR 5891 (nbr5891-half-even-v1); {regra}",
        )


def conferir_item(
    erros: Coletor, item: int, ibscbs: IbsCbsIn, *, regra: str, regra_soma: str
) -> None:
    """Aritmética do `gIBSCBS` do item e `vIBS = vIBSUF + vIBSMun` (`regra_soma` é a regra do Anexo I do documento)."""
    g = ibscbs.gIBSCBS
    if g is None:
        return
    aritmetica(
        erros, item, "gIBSUF", g.vBC_cents, g.gIBSUF.pIBSUF_ppm, g.gIBSUF.vIBSUF_cents, regra=regra
    )
    aritmetica(
        erros,
        item,
        "gIBSMun",
        g.vBC_cents,
        g.gIBSMun.pIBSMun_ppm,
        g.gIBSMun.vIBSMun_cents,
        regra=regra,
    )
    aritmetica(erros, item, "gCBS", g.vBC_cents, g.gCBS.pCBS_ppm, g.gCBS.vCBS_cents, regra=regra)
    soma = g.gIBSUF.vIBSUF_cents + g.gIBSMun.vIBSMun_cents
    if g.vIBS_cents != soma:
        erros.add(
            CodigoErro.TRIBUTO_INCONSISTENTE,
            item=item,
            grupo="gIBSCBS.vIBS",
            esperado=soma,
            recebido=g.vIBS_cents,
            regra=f"vIBS = vIBSUF + vIBSMun ({regra_soma})",
        )


def somar(itens: Iterable[tuple[int, IbsCbsIn]]) -> TotaisIbsCbs:
    """Totais pela soma dos itens com o sinal de cada um (cClass de dedução subtrai, §7.6)."""
    grupos = [(sinal, g.gIBSCBS) for sinal, g in itens if g.gIBSCBS is not None]
    return TotaisIbsCbs(
        vBC=sum(s * g.vBC_cents for s, g in grupos),
        vIBSUF=sum(s * g.gIBSUF.vIBSUF_cents for s, g in grupos),
        vIBSMun=sum(s * g.gIBSMun.vIBSMun_cents for s, g in grupos),
        vIBS=sum(s * g.vIBS_cents for s, g in grupos),
        vCBS=sum(s * g.gCBS.vCBS_cents for s, g in grupos),
    )


def pares_total(informado: IbsCbsTotIn, totais: TotaisIbsCbs) -> list[tuple[str, int | None, int]]:
    """(tag, informado, calculado) do `IBSCBSTot`, para a conferência do total."""
    return [
        ("IBSCBSTot.vBCIBSCBS_cents", informado.vBCIBSCBS_cents, totais.vBC),
        ("IBSCBSTot.vIBSUF_cents", informado.vIBSUF_cents, totais.vIBSUF),
        ("IBSCBSTot.vIBSMun_cents", informado.vIBSMun_cents, totais.vIBSMun),
        ("IBSCBSTot.vIBS_cents", informado.vIBS_cents, totais.vIBS),
        ("IBSCBSTot.vCBS_cents", informado.vCBS_cents, totais.vCBS),
    ]


def moeda(centavos: int) -> str:
    return f"{Decimal(centavos).scaleb(-2):.2f}"


def percentual(ppm: int) -> str:
    """ppm (1 % = 10 000) em percentual: duas casas quando bastam, quatro quando a alíquota as tem."""
    valor = Decimal(ppm).scaleb(-4)
    return f"{valor:.2f}" if valor == valor.quantize(Decimal("0.01")) else f"{valor:.4f}"


def _sub(pai: etree._Element, tag: str, texto: str | None = None) -> etree._Element:
    elemento = etree.SubElement(pai, tag)
    if texto is not None:
        elemento.text = texto
    return elemento


def escrever_item(imposto: etree._Element, ibscbs: IbsCbsIn) -> None:
    grupo = _sub(imposto, "IBSCBS")
    _sub(grupo, "CST", ibscbs.CST)
    _sub(grupo, "cClassTrib", ibscbs.cClassTrib)
    if ibscbs.indDoacao is not None:
        _sub(grupo, "indDoacao", ibscbs.indDoacao)
    g = ibscbs.gIBSCBS
    if g is None:
        return
    valores = _sub(grupo, "gIBSCBS")
    _sub(valores, "vBC", moeda(g.vBC_cents))
    uf = _sub(valores, "gIBSUF")
    _sub(uf, "pIBSUF", percentual(g.gIBSUF.pIBSUF_ppm))
    _sub(uf, "vIBSUF", moeda(g.gIBSUF.vIBSUF_cents))
    mun = _sub(valores, "gIBSMun")
    _sub(mun, "pIBSMun", percentual(g.gIBSMun.pIBSMun_ppm))
    _sub(mun, "vIBSMun", moeda(g.gIBSMun.vIBSMun_cents))
    _sub(valores, "vIBS", moeda(g.vIBS_cents))
    cbs = _sub(valores, "gCBS")
    _sub(cbs, "pCBS", percentual(g.gCBS.pCBS_ppm))
    _sub(cbs, "vCBS", moeda(g.gCBS.vCBS_cents))


def escrever_total(total: etree._Element, totais: TotaisIbsCbs) -> None:
    """`IBSCBSTot` (obrigatório nos dois leiautes), com `vDif` e `vDevTrib` zerados."""
    grupo = _sub(total, "IBSCBSTot")
    _sub(grupo, "vBCIBSCBS", moeda(totais.vBC))
    g_ibs = _sub(grupo, "gIBS")
    for tag, valor in (("gIBSUF", totais.vIBSUF), ("gIBSMun", totais.vIBSMun)):
        parcela = _sub(g_ibs, tag)
        _sub(parcela, "vDif", moeda(0))
        _sub(parcela, "vDevTrib", moeda(0))
        _sub(parcela, f"v{tag[1:]}", moeda(valor))
    _sub(g_ibs, "vIBS", moeda(totais.vIBS))
    g_cbs = _sub(grupo, "gCBS")
    _sub(g_cbs, "vDif", moeda(0))
    _sub(g_cbs, "vDevTrib", moeda(0))
    _sub(g_cbs, "vCBS", moeda(totais.vCBS))


__all__ = [
    "Coletor",
    "GrupoIbsCbsIn",
    "IbsCbsIn",
    "IbsCbsTotIn",
    "TotaisIbsCbs",
    "aritmetica",
    "calculado",
    "conferir_item",
    "escrever_item",
    "escrever_total",
    "moeda",
    "pares_total",
    "percentual",
    "somar",
]
