"""CRT x `tpRegimeIBSCBS` x grupos do IBS/CBS: a tabela que a NF-e/NFC-e e o CT-e têm igual.

Fontes: NT 2026.005 v1.01 da NF-e, §2.1 e §2.3 (p. 5 e 6), e NT CT-e 2026.005 SN v1.01, §4 e §6. A mesma tabela nos
dois documentos; o que muda é o efeito. O CT-e tem uma rejeição para cada linha (1090 a 1092 e 1100 a 1107) e recusa
tudo; a NF-e não tem nenhuma e só recusa o que contraria a tabela (`app.rtc.nfe`). Por isso aqui sai **o que** diverge,
e cada documento diz a regra e decide se recusa.

| CRT | `tpRegimeIBSCBS` | `gIBSCBS` | `gTribSN` |
|---|---|---|---|
| 1 ou 2 | 1 | sim | não |
| 1 | ausente | não | `gIBSSN` e `gCBSSN` |
| 2 | ausente | sim | `gCBSSN` |
| 3 | 2 | sim | `gIBSSN` e `gCBSSN` |
| 3 | 3 | sim | `gCBSSN` |
| 3 | 4 | sim | não |
| 4 (MEI) | ausente | não | não |
"""

from __future__ import annotations

from collections.abc import Iterator
from enum import Enum, auto

#: `tpRegimeIBSCBS` aceitos em cada CRT, além da ausência.
REGIMES = {
    "1": frozenset({"1"}),
    "2": frozenset({"1"}),
    "3": frozenset({"2", "3", "4"}),
    "4": frozenset[str](),
}


class Quebra(Enum):
    MEI_COM_GRUPOS = auto()
    GIBSCBS_INDEVIDO = auto()
    SIMPLES_INCOMPLETO = auto()
    SIMPLES_INDEVIDO = auto()
    SEM_CBS_DO_SIMPLES = auto()
    IBS_DO_SIMPLES_INDEVIDO = auto()
    PENDENTE_INCOMPLETO = auto()


def regime_cabe(crt: str, regime: str | None) -> bool:
    """`tpRegimeIBSCBS` ausente ou previsto para o CRT."""
    return regime is None or regime in REGIMES.get(crt, frozenset())


def optante_ou_pendente(crt: str, regime: str | None) -> bool:
    """Optante do Simples Nacional (CRT 1, 2 ou 4) ou do regime normal com a opção pendente (CRT 3 com regime)."""
    return crt != "3" or regime is not None


def quebras_dos_grupos(
    crt: str, regime: str | None, *, gibscbs: bool, gtribsn: bool, ibs_sn: bool, cbs_sn: bool
) -> Iterator[Quebra]:
    """O que o item informou (ou deixou de informar) fora da linha da tabela do CRT e do regime."""
    caso = (crt, regime)
    if crt == "4":
        if gibscbs or gtribsn:
            yield Quebra.MEI_COM_GRUPOS
    elif caso == ("1", None):
        if gibscbs:
            yield Quebra.GIBSCBS_INDEVIDO
        if not (ibs_sn and cbs_sn):
            yield Quebra.SIMPLES_INCOMPLETO
    elif caso in {("1", "1"), ("2", "1"), ("3", "4")}:
        if gtribsn:
            yield Quebra.SIMPLES_INDEVIDO
    elif caso in {("2", None), ("3", "3")}:
        if not cbs_sn:
            yield Quebra.SEM_CBS_DO_SIMPLES
        if ibs_sn:
            yield Quebra.IBS_DO_SIMPLES_INDEVIDO
    elif caso == ("3", "2") and not (gibscbs and ibs_sn and cbs_sn):
        yield Quebra.PENDENTE_INCOMPLETO


__all__ = ["REGIMES", "Quebra", "optante_ou_pendente", "quebras_dos_grupos", "regime_cabe"]
