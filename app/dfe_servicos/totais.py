"""Totais das notas-fatura: o que NF3e, NFCom, NFAg e NFGás somam do mesmo jeito.

Cada campo do grupo `total` é a soma do campo nos itens com o sinal do item (observação geral do grupo totais do Anexo I de
cada MOC). A NT 2027.001 v1.00 mantém o sinal e muda o resto, com o cronograma da p. 3, "Adequação na totalização da nota
fatura": homologação até 11/01/2027 e produção até 18/01/2027. O regime novo vale daí em diante; antes, vale o anterior.

- **Resíduo de arredondamento** (NF3e e NFAg §5.4, p. 10; NFCom §8.4, p. 13; NFGás §7.4, p. 10): soma de -0,01 vai como 0,00.
- **Disposição transitória** (NF3e, NFAg e NFGás §4.1, p. 7; NFCom §7.1, p. 10): de 01/01/2027 até a véspera do regime novo, a soma
  negativa dos totais de IBS, CBS, Simples, estorno e valor líquido vai como 0,00. A lista traz também a 459 (`vProd`), mas não
  a regra que proíbe a soma negativa dele, e o §5.3.1 a mantém: `vProd` negativo continua recusado.
- **Item de ajuste** (cClass 9000101, rejeição 1093): NF3e e NFAg §5.3.1, p. 9; NFCom §8.3.1, p. 13; NFGás §7.3.1, p. 10.
- **`vTotDFe`** (rejeição 365): a data é a da incidência, em `app.tributario.incidencia`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any, Final

from app.core.catalogo_erros import CodigoErro
from app.dfe_servicos.ibscbs import TotaisIbsCbs
from app.rtc.tabelas import CCLASS_AJUSTE
from app.tributario import incidencia

INICIO_EM_HOMOLOGACAO: Final = date(2027, 1, 11)
INICIO_EM_PRODUCAO: Final = date(2027, 1, 18)
INICIO_DA_TRANSICAO: Final = date(2027, 1, 1)
#: Classificação do IBS e da CBS do item de ajuste (NT 2027.001 v1.00, §5.2.1 da NF3e, p. 8).
CLASSIFICACAO_DO_AJUSTE: Final = ("410", "410999")
_SEM_REGRA_PROPRIA: Final = "XSD do leiaute: o campo não admite valor negativo"


def sinal(prod: Any) -> int:
    """`cClass` que começa com 5 deduz, `indDevolucao` também multiplica por -1, e os dois juntos voltam ao sinal de
    origem."""
    deducao = -1 if prod.cClass.startswith("5") else 1
    return -deducao if prod.indDevolucao else deducao


@dataclass(frozen=True, slots=True)
class Regime:
    """As regras de totalização da data de emissão (de Brasília) no ambiente."""

    emissao: date
    homologacao: bool

    @property
    def adequado(self) -> bool:
        return self.emissao >= (INICIO_EM_HOMOLOGACAO if self.homologacao else INICIO_EM_PRODUCAO)

    @property
    def transitorio(self) -> bool:
        return self.emissao >= INICIO_DA_TRANSICAO and not self.adequado

    def fechar(self, soma: int, *, na_transicao: bool = False) -> int:
        """O valor que vai ao campo do total. `na_transicao`: o campo está na lista da disposição transitória. Soma negativa
        que não cabe em nenhum dos casos volta como está, para ser recusada."""
        if (self.adequado and soma == -1) or (self.transitorio and na_transicao and soma < 0):
            return 0
        return soma

    def fechar_ibscbs(self, totais: TotaisIbsCbs) -> TotaisIbsCbs:
        def par(valores: tuple[int, int]) -> tuple[int, int]:
            a, b = valores
            return self.fechar(a, na_transicao=True), self.fechar(b, na_transicao=True)

        v_uf, v_mun = par((totais.vIBSUF, totais.vIBSMun))
        return replace(
            totais,
            vBC=self.fechar(totais.vBC),
            vIBSUF=v_uf,
            vIBSMun=v_mun,
            # Rejeição 356: o total do IBS é o total da UF mais o do município.
            vIBS=v_uf + v_mun,
            vCBS=self.fechar(totais.vCBS, na_transicao=True),
            uf=par(totais.uf),
            mun=par(totais.mun),
            cbs=par(totais.cbs),
            sn=totais.sn and par(totais.sn),
            estorno=totais.estorno and par(totais.estorno),
        )

    def por_fora(self, totais: TotaisIbsCbs | None) -> int:
        """IBS e CBS que integram o `vTotDFe`: nada até 28/02/2027 (NT 2027.001 v1.00, p. 3)."""
        if totais is None or not incidencia.ha_incidencia(self.emissao):
            return 0
        return totais.vIBS + totais.vCBS

    def v_tot_dfe(self, v_nf: int, totais: TotaisIbsCbs | None, prods: Iterable[Any]) -> int:
        """Rejeição 365: `vNF` até 28/02/2027; depois, mais o IBS e a CBS e menos o `vProd` do item de ajuste."""
        if not incidencia.ha_incidencia(self.emissao):
            return v_nf
        ajuste = sum(p.vProd_cents for p in prods if p.cClass == CCLASS_AJUSTE)
        return v_nf + self.por_fora(totais) - ajuste


def conferir_negativos(
    add: Callable[..., None],
    pares: Iterable[tuple[str, int | None, int]],
    regras: Mapping[str, str],
) -> None:
    """Recusa o total negativo de `pares` (tag, informado, calculado); `regras` dá a regra do Anexo I de cada tag."""
    for tag, _, calculado in pares:
        if calculado < 0:
            add(
                CodigoErro.REGRA_LEIAUTE,
                campo=f"total.{tag.removesuffix('_cents')}",
                regra=f"{regras.get(tag, _SEM_REGRA_PROPRIA)}: soma negativa",
            )


@dataclass(frozen=True, slots=True)
class ItemDaFatura:
    n: int
    #: `cClass`, `indDevolucao`, `qFaturada_dec`, `vProd_cents` e, no modelo que o monta, `vItemLiq_dec`.
    prod: Any
    #: Grupo de tributos do item, com `IBSCBS`; `indSemCST` no modelo que o tem.
    imposto: Any


def _tem_valor(dados: object) -> bool:
    """Algum campo de dinheiro (`_cents`) diferente de zero, em qualquer nível."""
    if isinstance(dados, dict):
        return any(
            bool(v) if k.endswith("_cents") else _tem_valor(v)
            for k, v in dados.items()
            if k != "vProd_cents"
        )
    return False


def conferir_ajuste(
    add: Callable[..., None],
    itens: Sequence[ItemDaFatura],
    *,
    por_fora: int,
    regra: str,
    sem_cst: bool = True,
) -> None:
    """Rejeição 1093: o que o item de ajuste técnico tem de ser e quando ele cabe. `por_fora` é o IBS mais a CBS do `vTotDFe` (T).
    Como T é zero até 28/02/2027, o item só cabe desde 01/03/2027. `sem_cst`: o leiaute do modelo tem `indSemCST`."""
    ajustes = [i for i in itens if i.prod.cClass == CCLASS_AJUSTE]
    soma = sum(sinal(i.prod) * i.prod.vProd_cents for i in itens if i.prod.cClass != CCLASS_AJUSTE)
    for ordem, item in enumerate(ajustes):
        prod, imposto = item.prod, item.imposto
        valor, grupo = prod.vProd_cents, imposto.IBSCBS
        classificacao = (grupo.CST, grupo.cClassTrib) if grupo is not None else None
        for falha, campo, motivo in (
            (ordem > 0, "prod.cClass", "só um item de ajuste por documento"),
            (
                classificacao != CLASSIFICACAO_DO_AJUSTE,
                "imposto.IBSCBS.cClassTrib",
                "o item de ajuste leva CST 410 e cClassTrib 410999",
            ),
            (
                sem_cst and not imposto.indSemCST,
                "imposto.indSemCST",
                "o item de ajuste leva indSemCST, sem grupo de ICMS",
            ),
            (bool(prod.indDevolucao), "prod.indDevolucao", "o item de ajuste não é devolução"),
            (
                getattr(prod, "vItemLiq_dec", None) is not None,
                "prod.vItemLiq_dec",
                "o item de ajuste não leva valor líquido",
            ),
            (Decimal(prod.qFaturada_dec) != 1, "prod.qFaturada_dec", "a quantidade é 1"),
            (
                _tem_valor(imposto.model_dump()),
                "imposto",
                "o item de ajuste não leva valor de tributo",
            ),
            (
                soma >= 0,
                "prod.cClass",
                "só cabe quando a soma do vProd dos demais itens é negativa",
            ),
            (
                soma < 0 and valor != -soma,
                "prod.vProd_cents",
                f"o vProd tem de zerar a soma dos demais itens ({-soma} centavos)",
            ),
            (
                valor > por_fora,
                "prod.vProd_cents",
                f"o vProd não pode passar do IBS mais a CBS do vTotDFe ({por_fora} centavos), que é zero até 28/02/2027",
            ),
        ):
            if falha:
                add(CodigoErro.REGRA_LEIAUTE, item=item.n, campo=campo, regra=f"{regra}: {motivo}")


__all__ = [
    "CLASSIFICACAO_DO_AJUSTE",
    "INICIO_DA_TRANSICAO",
    "INICIO_EM_HOMOLOGACAO",
    "INICIO_EM_PRODUCAO",
    "ItemDaFatura",
    "Regime",
    "conferir_ajuste",
    "conferir_negativos",
    "sinal",
]
