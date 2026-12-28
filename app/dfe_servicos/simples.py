"""Regras do Simples Nacional no IBS e na CBS: `tpRegimeIBSCBS` do emitente e `gTribSN` do item.

Fonte: as NT 2026.005 v1.02 (Simples Nacional) da NFCom, do BP-e e do CT-e, que têm o mesmo texto nos §§2.2, 4 e 6. O que cada par
CRT x `tpRegimeIBSCBS` informa:

| CRT | tpRegimeIBSCBS | gIBSCBS | gTribSN |
|---|---|---|---|
| 1 | ausente | não | gIBSSN e gCBSSN |
| 2 | ausente | sim, com a CBS zerada | só gCBSSN |
| 1 ou 2 | 1 (regime regular) | sim | não |
| 3 | 2 (opção pendente pelo CRT 1) | sim | gIBSSN e gCBSSN |
| 3 | 3 (opção pendente pelo CRT 2) | sim | só gCBSSN |
| 3 | 4 (opção pendente, com regime regular) | sim | não |

O `gIBSCBS` é "caso seja exigido pelo CST" (regra 01, rejeição 315), conferida no documento. A única exceção que vale é a do
CRT 1 sem regime: a outra, que dispensava os CRT 1, 2 e 4, está riscada no PDF (p. 6, na v1.01 e na v1.02). As alíquotas e
os valores do `gTribSN` vêm do cliente: a NT não dá a conta, e o motor não a inventa.

Vigência: tudo já vale em homologação. Em produção, a v1.02 marcou uma a uma as regras 1101, 1103 a 1106, 1108 e 1109 com
"aplicável no ambiente de produção a partir de 01/03/2027" (pp. 6 a 8). As outras (315, 1090 a 1092, 1100, 1102, 1107) não têm
a marca e seguem implantadas desde 14/12/2026; antes disso, só para quem já informa uma das tags. Enquanto a regra marcada
não vale, o grupo informado é montado como veio e a resposta avisa (`SIMPLES_REGRA_ADIADA`). O item sem o grupo `IBSCBS` não é recusado: a regra
001 das NT 2025.001 RTC não o exige do Simples e manda aplicar as demais "se o grupo for informado".

Fora: CRT 4 (1092 e 1107), que o `TCRT` do XSD da NFCom e do BP-e não aceita, e a compra governamental da União (1108 e
1109), cujo `gCompraGov` os dois pedidos não têm.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator
from datetime import date

from app.core.catalogo_erros import CodigoErro
from app.dfe_servicos.ibscbs import IbsCbsComSnIn
from app.rtc.regras import Registrar
from app.tributario import incidencia

PRODUCAO_DESDE = date(2026, 12, 14)
_IMPLANTACAO, _INCIDENCIA = "implantação", "incidência"
#: Desde quando cada rejeição da NT 2026.005 v1.02 vale em produção (§§ 4, 6 e 7): na implantação (14/12/2026) ou, com a marca da
#: v1.02, na data da incidência (01/03/2027, `app.tributario.incidencia`). A lista é a mesma na NFCom, no BP-e e no CT-e.
EM_PRODUCAO = {
    "315": _IMPLANTACAO,
    "326": _IMPLANTACAO,
    "1090": _IMPLANTACAO,
    "1091": _IMPLANTACAO,
    "1092": _IMPLANTACAO,
    "1100": _IMPLANTACAO,
    "1101": _INCIDENCIA,
    "1102": _IMPLANTACAO,
    "1103": _INCIDENCIA,
    "1104": _INCIDENCIA,
    "1105": _INCIDENCIA,
    "1106": _INCIDENCIA,
    "1107": _IMPLANTACAO,
    "1108": _INCIDENCIA,
    "1109": _INCIDENCIA,
    "1110": _IMPLANTACAO,
    "1111": _IMPLANTACAO,
    "1112": _IMPLANTACAO,
}
ADIADAS = frozenset(r for r, marco in EM_PRODUCAO.items() if marco == _INCIDENCIA)
CRT_SIMPLES = "1"
CRT_EXCESSO_SUBLIMITE = "2"
CRT_REGIME_NORMAL = "3"
CRT_MEI = "4"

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


def vigente(rejeicao: str, emissao: date, *, homologacao: bool) -> bool:
    """A regra vale: já em homologação; em produção, na data da v1.02 (a marca da regra ou o histórico, p. 3)."""
    if homologacao:
        return True
    if EM_PRODUCAO[rejeicao] == _INCIDENCIA:
        return incidencia.ha_incidencia(emissao)
    return emissao >= PRODUCAO_DESDE


def exige_gibscbs(crt: str, regime: str | None, emissao: date, *, homologacao: bool) -> bool:
    """O emitente está sujeito à 315 (§6, regra 01). O MEI fica fora porque a 1107 lhe veda o grupo."""
    dispensado = crt == CRT_MEI or (crt, regime) == (CRT_SIMPLES, None)
    return not dispensado and vigente("315", emissao, homologacao=homologacao)


def excesso_sem_regime_regular(crt: str, regime: str | None) -> bool:
    """O caso da CBS zerada (§6, regras 05 e 06, rejeição 326)."""
    return crt == CRT_EXCESSO_SUBLIMITE and regime is None


def texto(rejeicao: str) -> str:
    return f"{_TEXTO[rejeicao]} (rejeição {rejeicao})"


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


def violacoes(crt: str, regime: str | None, grupos: Collection[str]) -> Iterator[tuple[str, str]]:
    """(tag, rejeição) do §6, regras 02 a 04 e 07 a 10. `grupos`: as tags que o item tem, entre `gIBSCBS`, `gTribSN`,
    `gIBSSN` e `gCBSSN`. Par que o §4 recusa, ou CRT 3 sem o regime, não tem regra aqui."""
    tem_ibs, tem_cbs = "gIBSSN" in grupos, "gCBSSN" in grupos
    caso = (crt, regime)
    if caso == (CRT_SIMPLES, None) and "gIBSCBS" in grupos:
        yield "gIBSCBS", "1100"
    if caso in _REGIME_REGULAR and "gTribSN" in grupos:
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
    emissao: date,
    homologacao: bool,
    nt: str,
    **onde: object,
) -> None:
    """§6: os grupos que o item leva. `onde` identifica o item na recusa."""
    simples = grupo.gTribSN
    usa_as_tags = regime is not None or simples is not None
    grupos = {
        tag
        for tag, valor in (
            ("gIBSCBS", grupo.gIBSCBS),
            ("gTribSN", simples),
            ("gIBSSN", simples and simples.gIBSSN),
            ("gCBSSN", simples and simples.gCBSSN),
        )
        if valor is not None
    }
    for tag, rejeicao in violacoes(crt, regime, grupos):
        if not vigente(rejeicao, emissao, homologacao=homologacao) and (
            rejeicao in ADIADAS or not usa_as_tags
        ):
            continue
        registrar(
            CodigoErro.REGRA_LEIAUTE,
            **onde,
            grupo=tag,
            regra=f"{nt} §6 (rejeição {rejeicao}): {_TEXTO[rejeicao]}",
        )


__all__ = [
    "ADIADAS",
    "CRT_EXCESSO_SUBLIMITE",
    "CRT_REGIME_NORMAL",
    "CRT_SIMPLES",
    "EM_PRODUCAO",
    "PRODUCAO_DESDE",
    "SAIDA_REGIME_REGULAR",
    "conferir_emitente",
    "conferir_item",
    "excesso_sem_regime_regular",
    "exige_gibscbs",
    "texto",
    "vigente",
    "violacoes",
]
