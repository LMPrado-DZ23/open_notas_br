"""NF-e (55) e NFC-e (65) do Simples Nacional na Reforma: `tpRegimeIBSCBS`, `cAtivSN` e o grupo `IBSCBS` pelo regime.

Norma: NT 2026.005 v1.01 (`F-MT3-NT-2026-005-V1.01`), itens 2.1 a 2.4, em produção desde 14/12/2026.

| CRT | `tpRegimeIBSCBS` | `cAtivSN` | `gIBSCBS` | `gTribSN` |
|---|---|---|---|---|
| 1 ou 2, com opção pelo regime regular | 1 | sim | sim | **não** |
| 1, sem opção | ausente | sim | **não** | sim |
| 2, sem opção | ausente | sim | sim, com a CBS zerada | sim, só com o `gCBSSN` |
| 3, com opção pelo Simples pendente (CRT 1) | 2 | sim | sim | sim |
| 3, com opção pelo Simples pendente (CRT 2) | 3 | sim | sim | sim, só com o `gCBSSN` |
| 3, com opção pendente e regime regular | 4 | sim | sim | **não** |
| 3, sem pendência | ausente | **não** | sim | **não** |
| 4 (MEI) | ausente | **não** | **não informa o `IBSCBS`** | **não** |

O motor recusa só o que a tabela **veda**. O que ela manda informar e nenhuma regra de validação cobra (`cAtivSN`,
`gTribSN`) não é recusado: `cAtivSN` ausente vira aviso (`app.contrato_v2.avisos`). A NT não tem número de rejeição para
estas vedações, por isso a recusa cita o item dela.

A tabela é do fornecimento (item 2.3): só a NF-e normal (`finNFe` 1) é conferida. A devolução espelha a nota original (item
2.4), inclusive a do MEI que devolve compra feita a quem é do regime regular. A CBS do CRT 2 sem opção sai zerada nas duas
leituras possíveis da célula "gCBS, com alíquota zerada"; as alíquotas do IBS dele seguem a UB18-10 e a UB37-10, que não
o excetuam.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.core.catalogo_erros import CodigoErro
from app.nfe.vigencias import IBSCBS_PELO_REGIME

if TYPE_CHECKING:
    from app.rtc.nfe import ContextoNfe
    from app.rtc.regras import Registrar

NT_SIMPLES = "NT 2026.005 v1.01"
#: Item 2.1: valores de `tpRegimeIBSCBS` por CRT. O MEI (CRT 4) não informa.
REGIMES_POR_CRT = {"1": ("1",), "2": ("1",), "3": ("2", "3", "4")}
#: Excesso de sublimite, atual ou pendente, sem o regime regular: o IBS sai pelo gIBSCBS e o gTribSN, só com o gCBSSN.
SO_CBS_NO_SIMPLES = frozenset({("2", None), ("3", "3")})
#: CST da tributação monofásica de combustíveis: fora da tabela, com `gIBSCBSMono` e sem `gTribSN` (item 2.3).
CST_MONOFASICO = "620"


def informa_ativ_sn(crt: str, tp_regime: str | None) -> bool:
    """Item 2.2: `cAtivSN` é do Simples (CRT 1 ou 2) e do regime normal com opção pendente (CRT 3 com `tpRegimeIBSCBS`)."""
    return crt in {"1", "2"} or (crt == "3" and tp_regime is not None)


def conferir_regime_do_emitente(registrar: Registrar, crt: str, tp_regime: str | None) -> None:
    """Item 2.1: "A tag não deve ser informada para situações diversas das mencionadas acima"."""
    aceitos = REGIMES_POR_CRT.get(crt, ())
    if tp_regime is None or tp_regime in aceitos:
        return
    registrar(
        CodigoErro.REGRA_LEIAUTE,
        tag="emit/tpRegimeIBSCBS",
        regra=f"{NT_SIMPLES}, 2.1 (C21a): valor não permitido para o CRT {crt}",
        esperado=list(aceitos) or "ausente",
        recebido=tp_regime,
    )


def _vedacoes(ctx: ContextoNfe, ibscbs: Any) -> list[tuple[str, str, object, object]]:
    """(tag, regra, esperado, recebido) de cada grupo que a tabela do item 2.3 manda não informar."""
    if ctx.crt == "4":
        motivo = "o MEI (CRT 4) não informa o grupo IBSCBS"
        return [("IBSCBS", motivo, "ausente", "informado")]
    achadas: list[tuple[str, str, object, object]] = []
    if ibscbs.gTribSN is not None:
        fora_do_simples = (ctx.crt == "3" and ctx.tp_regime is None) or ctx.tp_regime in {"1", "4"}
        if fora_do_simples or ibscbs.CST == CST_MONOFASICO:
            motivo = (
                "o CST 620 (monofásico de combustíveis) não leva gTribSN"
                if ibscbs.CST == CST_MONOFASICO
                else "gTribSN só no Simples sem o regime regular do IBS e da CBS"
            )
            achadas.append(("IBSCBS/gTribSN", motivo, "ausente", "informado"))
        elif (ctx.crt, ctx.tp_regime) in SO_CBS_NO_SIMPLES and ibscbs.gTribSN.gIBSSN is not None:
            motivo = "no excesso de sublimite, o gTribSN leva só o gCBSSN"
            achadas.append(("IBSCBS/gTribSN/gIBSSN", motivo, "ausente", "informado"))
    g = ibscbs.gIBSCBS
    if g is None or ctx.tp_regime is not None:
        return achadas
    if ctx.crt == "1":
        motivo = "CRT 1 sem tpRegimeIBSCBS não informa o gIBSCBS"
        achadas.append(("IBSCBS/gIBSCBS", motivo, "ausente (ou tpRegimeIBSCBS=1)", "informado"))
    elif ctx.crt == "2" and g.gCBS.pCBS_ppm != 0:
        motivo = "CRT 2 sem tpRegimeIBSCBS informa a CBS com alíquota zerada"
        achadas.append(("IBSCBS/gIBSCBS/gCBS/pCBS", motivo, 0, g.gCBS.pCBS_ppm))
    return achadas


def conferir_item_pelo_regime(
    registrar: Registrar, item: int, ctx: ContextoNfe, *, ibscbs: Any | None, c_ativ_sn: str | None
) -> None:
    """`cAtivSN` pelo regime (item 2.2) e, desde 2027, os grupos que a tabela do item 2.3 veda."""
    if c_ativ_sn is not None and not informa_ativ_sn(ctx.crt, ctx.tp_regime):
        registrar(
            CodigoErro.REGRA_LEIAUTE,
            item=item,
            tag="prod/cAtivSN",
            regra=(
                f"{NT_SIMPLES}, 2.2 (I17d): só do emitente CRT 1 ou 2, ou CRT 3 com tpRegimeIBSCBS 2, 3 ou 4"
            ),
            esperado="ausente",
            recebido=c_ativ_sn,
        )
    if ibscbs is None or ctx.fin_nfe != "1" or not IBSCBS_PELO_REGIME.vale_em(ctx.emissao):
        return
    for tag, motivo, esperado, recebido in _vedacoes(ctx, ibscbs):
        registrar(
            CodigoErro.REGRA_LEIAUTE,
            item=item,
            tag=tag,
            regra=f"{NT_SIMPLES}, 2.3: {motivo}",
            esperado=esperado,
            recebido=recebido,
        )


__all__ = [
    "NT_SIMPLES",
    "REGIMES_POR_CRT",
    "conferir_item_pelo_regime",
    "conferir_regime_do_emitente",
    "informa_ativ_sn",
]
