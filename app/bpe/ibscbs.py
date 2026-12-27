"""IBS, CBS e Simples Nacional do BP-e, do BP-e TA e de cada trecho do BP-e TM: as contas e as regras do grupo `IBSCBS`.

O pedido do BP-e tem um `gIBSCBS` simples (sem diferimento, devolução, redução nem tributação regular); a escrita, a soma
e as regras do Simples são as do núcleo comum (`app.dfe_servicos`), que lê os mesmos nomes de tag. Fontes: NT BP-e 2025.001
RTC v1.14a (contas e total do TM) e NT BP-e 2026.005 v1.01 (Simples Nacional).
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from app.bpe.conferencia import Coletor, aritmetica
from app.core.catalogo_erros import CodigoErro
from app.core.fiscal import FUSO_BRASILIA
from app.dfe_servicos import simples
from app.dfe_servicos.ibscbs import IbsCbsComSnIn
from app.rtc import tabelas

if TYPE_CHECKING:
    from app.bpe.pedido import EmitenteBPeIn, IbsCbsBpeIn
    from app.bpe.pedido_ta import EmitenteTAIn

NT_SN = "NT BP-e 2026.005 v1.01"


def no_nucleo(grupo: IbsCbsBpeIn) -> IbsCbsComSnIn:
    """O grupo do BP-e no modelo do núcleo comum: os mesmos nomes de tag, com os grupos que o BP-e não monta ausentes."""
    return IbsCbsComSnIn.model_validate(grupo.model_dump(exclude_none=True))


def _conferir_contas(erros: Coletor, grupo: IbsCbsComSnIn, onde: str, regra: str) -> None:
    g = grupo.gIBSCBS
    if g is None:
        return
    for tag, ppm, valor in (
        ("gIBSUF", g.gIBSUF.pIBSUF_ppm, g.gIBSUF.vIBSUF_cents),
        ("gIBSMun", g.gIBSMun.pIBSMun_ppm, g.gIBSMun.vIBSMun_cents),
        ("gCBS", g.gCBS.pCBS_ppm, g.gCBS.vCBS_cents),
    ):
        aritmetica(erros, f"{onde}{tag}", g.vBC_cents, ppm, valor, regra)
    soma = g.gIBSUF.vIBSUF_cents + g.gIBSMun.vIBSMun_cents
    if g.vIBS_cents != soma:
        erros.add(
            CodigoErro.TRIBUTO_INCONSISTENTE,
            grupo=f"{onde}gIBSCBS.vIBS",
            esperado=soma,
            recebido=g.vIBS_cents,
            regra=f"vIBS = vIBSUF + vIBSMun; {regra}",
        )


def _conferir_simples(
    erros: Coletor,
    grupo: IbsCbsComSnIn,
    emitente: EmitenteBPeIn | EmitenteTAIn,
    dh_emissao: datetime,
    ambiente: str,
    onde: str,
) -> None:
    """NT 2026.005 §6: grupos de cada CRT x regime (1100 a 1106), `gIBSCBS` exigido pelo CST no CRT 3 (315) e a CBS zerada
    do excesso de sublimite de 2027 em diante (326)."""
    dia = dh_emissao.astimezone(FUSO_BRASILIA).date()
    crt, regime = emitente.CRT, emitente.tpRegimeIBSCBS
    vigente = simples.exigido(dia, homologacao=ambiente != "producao")
    simples.conferir_item(
        erros.add, grupo, crt=crt, regime=regime, vigente=vigente, nt=NT_SN, campo=f"{onde}IBSCBS"
    )
    g = grupo.gIBSCBS
    if g is None:
        cst = tabelas.cst(grupo.CST, dia)
        if vigente and crt == simples.CRT_REGIME_NORMAL and cst is not None and cst.exige_gibscbs:
            erros.regra(
                f"{onde}IBSCBS.gIBSCBS",
                f"{NT_SN} §6 (rejeição 315): o CST {grupo.CST} exige o grupo",
            )
    elif simples.excesso_sem_regime_regular(crt, regime) and dia.year >= 2027 and g.gCBS.pCBS_ppm:
        erros.regra(
            f"{onde}IBSCBS.gIBSCBS.gCBS.pCBS_ppm",
            f"{NT_SN} §6, regra 06, exceção 3 (rejeição 326): a CBS do excesso de sublimite sem regime regular é zero; "
            f"{simples.SAIDA_REGIME_REGULAR} e a alíquota vigente",
            esperado=0,
            recebido=g.gCBS.pCBS_ppm,
        )


def conferir_emitente(erros: Coletor, emitente: EmitenteBPeIn | EmitenteTAIn) -> None:
    simples.conferir_emitente(
        erros.add,
        crt=emitente.CRT,
        regime=emitente.tpRegimeIBSCBS,
        nt=NT_SN,
        campo="emitente.tpRegimeIBSCBS",
    )


def conferir(
    erros: Coletor,
    grupo: IbsCbsBpeIn,
    emitente: EmitenteBPeIn | EmitenteTAIn,
    *,
    dh_emissao: datetime,
    ambiente: str,
    regra: str,
    onde: str = "",
) -> IbsCbsComSnIn:
    """Confere o grupo de um item e o devolve no modelo do núcleo. `onde` é o caminho do item ("" quando é um só) e
    `regra`, a fonte das contas no documento."""
    comum = no_nucleo(grupo)
    _conferir_contas(erros, comum, onde, regra)
    _conferir_simples(erros, comum, emitente, dh_emissao, ambiente, onde or "imp.")
    return comum


__all__ = ["NT_SN", "conferir", "conferir_emitente", "no_nucleo"]
