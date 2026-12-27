"""Regras do Simples Nacional no IBS e na CBS: `tpRegimeIBSCBS` do emitente e `gTribSN` do item.

Fonte: as NT 2026.005 v1.01 (Simples Nacional) da NFCom e do BP-e, que têm o mesmo texto nos §§2.2, 4 e 6. O que cada par
CRT x `tpRegimeIBSCBS` informa:

| CRT | tpRegimeIBSCBS | gIBSCBS | gTribSN |
|---|---|---|---|
| 1 | ausente | não | gIBSSN e gCBSSN |
| 2 | ausente | sim, com a CBS zerada | só gCBSSN |
| 1 ou 2 | 1 (regime regular) | sim | não |
| 3 | 2 (opção pendente pelo CRT 1) | sim | gIBSSN e gCBSSN |
| 3 | 3 (opção pendente pelo CRT 2) | sim | só gCBSSN |
| 3 | 4 (opção pendente, com regime regular) | sim | não |

O `gIBSCBS` é "caso seja exigido pelo CST" (regra 01, rejeição 315), conferida no documento. As alíquotas e os valores do
`gTribSN` vêm do cliente: a NT não dá a conta, e o motor não a inventa. As regras valem em homologação e, em produção,
desde 14/12/2026; antes disso, só para quem já informa uma das tags. O item sem o grupo `IBSCBS` não é recusado: a regra
001 das NT 2025.001 RTC não o exige do Simples e manda aplicar as demais "se o grupo for informado".

Fora: CRT 4 (1092 e 1107), que o `TCRT` do XSD da NFCom e do BP-e não aceita, e a compra governamental da União (1108 e
1109), cujo `gCompraGov` os dois pedidos não têm.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date

from app.core.catalogo_erros import CodigoErro
from app.dfe_servicos.ibscbs import IbsCbsComSnIn
from app.rtc.regras import Registrar

PRODUCAO_DESDE = date(2026, 12, 14)
CRT_SIMPLES = "1"
CRT_EXCESSO_SUBLIMITE = "2"
CRT_REGIME_NORMAL = "3"

#: (CRT, tpRegimeIBSCBS) -> (leva gIBSSN, rejeição do que falta, rejeição do gIBSSN que sobra). O gCBSSN vai em todos.
_COM_GTRIBSN = {
    ("1", None): (True, "1101", ""),
    ("2", None): (False, "1103", "1104"),
    ("3", "2"): (True, "1105", ""),
    ("3", "3"): (False, "1106", "1106"),
}
_REGIME_REGULAR = frozenset({("1", "1"), ("2", "1"), ("3", "4")})
#: O §2.1 manda o optante pelo regime regular dizer isso no emitente: sem a tag, o autorizador o trata como não optante.
SAIDA_REGIME_REGULAR = "quem optou pelo regime regular informa emitente.tpRegimeIBSCBS 1"
_TEXTO = {
    "1100": f"gIBSCBS não pode ser informado pelo optante do Simples sem regime regular; {SAIDA_REGIME_REGULAR}",
    "1101": "gTribSN com gIBSSN e gCBSSN é obrigatório para o optante do Simples sem regime regular; "
    f"{SAIDA_REGIME_REGULAR}",
    "1102": "gTribSN não deve ser informado pelo contribuinte no regime regular do IBS e da CBS",
    "1103": "gTribSN com gCBSSN é obrigatório no excesso de sublimite sem regime regular; "
    f"{SAIDA_REGIME_REGULAR}",
    "1104": "gIBSSN não deve ser informado no excesso de sublimite sem regime regular",
    "1105": "gTribSN com gIBSSN e gCBSSN é obrigatório na opção pendente pelo CRT 1 sem regime regular",
    "1106": "gTribSN só com gCBSSN é obrigatório na opção pendente pelo CRT 2 sem regime regular",
}


def exigido(emissao: date, *, homologacao: bool) -> bool:
    """A NT está em vigor: já em homologação e, em produção, desde 14/12/2026 (histórico, v1.01)."""
    return homologacao or emissao >= PRODUCAO_DESDE


def excesso_sem_regime_regular(crt: str, regime: str | None) -> bool:
    """O caso da CBS zerada (§6, regras 05 e 06, rejeição 326)."""
    return crt == CRT_EXCESSO_SUBLIMITE and regime is None


def conferir_emitente(
    registrar: Registrar, *, crt: str, regime: str | None, nt: str, campo: str
) -> None:
    """§4, regras 01 e 02: o `tpRegimeIBSCBS` informado cabe no CRT."""
    if regime is None:
        return
    aceitos, rejeicao = (("2", "3", "4"), "1091") if crt == CRT_REGIME_NORMAL else (("1",), "1090")
    if regime not in aceitos:
        registrar(
            CodigoErro.REGRA_LEIAUTE,
            campo=campo,
            regra=f"{nt} §4 (rejeição {rejeicao}): com CRT {crt}, tpRegimeIBSCBS só pode ser {', '.join(aceitos)}",
            recebido=regime,
        )


def _violacoes(crt: str, regime: str | None, grupo: IbsCbsComSnIn) -> Iterator[tuple[str, str]]:
    """(tag, rejeição) do §6, regras 02 a 04 e 07 a 10. Par que o §4 recusa, ou CRT 3 sem o regime, não tem regra aqui."""
    simples = grupo.gTribSN
    tem_ibs = simples is not None and simples.gIBSSN is not None
    tem_cbs = simples is not None and simples.gCBSSN is not None
    caso = (crt, regime)
    if caso == (CRT_SIMPLES, None) and grupo.gIBSCBS is not None:
        yield "gIBSCBS", "1100"
    if caso in _REGIME_REGULAR and simples is not None:
        yield "gTribSN", "1102"
    if caso in _COM_GTRIBSN:
        leva_ibs, falta, sobra = _COM_GTRIBSN[caso]
        if not tem_cbs or (leva_ibs and not tem_ibs):
            yield "gTribSN", falta
        if tem_ibs and not leva_ibs:
            yield "gTribSN.gIBSSN", sobra


def conferir_item(
    registrar: Registrar,
    grupo: IbsCbsComSnIn,
    *,
    crt: str,
    regime: str | None,
    vigente: bool,
    nt: str,
    **onde: object,
) -> None:
    """§6: os grupos que o item leva. `onde` identifica o item na recusa; `vigente` é o `exigido` do documento."""
    if not vigente and regime is None and grupo.gTribSN is None:
        return
    for tag, rejeicao in _violacoes(crt, regime, grupo):
        registrar(
            CodigoErro.REGRA_LEIAUTE,
            **onde,
            grupo=tag,
            regra=f"{nt} §6 (rejeição {rejeicao}): {_TEXTO[rejeicao]}",
        )


__all__ = [
    "CRT_EXCESSO_SUBLIMITE",
    "CRT_REGIME_NORMAL",
    "PRODUCAO_DESDE",
    "SAIDA_REGIME_REGULAR",
    "conferir_emitente",
    "conferir_item",
    "excesso_sem_regime_regular",
    "exigido",
]
