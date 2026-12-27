"""IBS, CBS e Simples Nacional do BP-e, do BP-e TA e de cada trecho do BP-e TM: as contas e as regras do grupo `IBSCBS`.

O pedido do BP-e tem um `gIBSCBS` simples (sem diferimento, devolução, redução nem tributação regular); a escrita, a soma
e as regras do Simples são as do núcleo comum (`app.dfe_servicos`), que lê os mesmos nomes de tag. Fontes: NT BP-e 2025.001
RTC v1.14a (contas e total do TM), NT BP-e 2026.004 v1.02 §3 (alíquotas do ano), NT BP-e 2027.001 v1.00, p. 3 (as da transição)
e NT BP-e 2026.005 v1.02 (Simples Nacional).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING

from app.bpe.conferencia import Coletor, aritmetica
from app.core.catalogo_erros import CodigoErro
from app.core.fiscal import em_brasilia
from app.dfe_servicos import simples
from app.dfe_servicos.ibscbs import IbsCbsComSnIn
from app.rtc import regras, tabelas
from app.tributario import incidencia

if TYPE_CHECKING:
    from app.bpe.pedido import EmitenteBPeIn, IbsCbsBpeIn
    from app.bpe.pedido_ta import EmitenteTAIn

NT_SN = "NT BP-e 2026.005 v1.02"
NT_ALIQUOTAS = "NT BP-e 2026.004 v1.02 §3"
ROTULOS = regras.Rotulos(
    regra={
        "aliquota.UF": f"{NT_ALIQUOTAS} (rejeição 316): alíquota do IBS da UF na data de emissão",
        "aliquota.Mun": f"{NT_ALIQUOTAS} (rejeição 321): alíquota do IBS do município na data de emissão",
        "aliquota.CBS": f"{NT_ALIQUOTAS} (rejeição 326): alíquota da CBS na data de emissão",
    },
    reducao_vedada_sem_aliquota=False,
    reducao_compra_gov_so_com_aliquota=False,
    compra_gov_uf=False,
)
REGRA_TOTAL = "NT BP-e 2027.001 v1.00 §6, p. 7 (rejeição 365)"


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


def _conferir_aliquotas(
    erros: Coletor,
    grupo: IbsCbsComSnIn,
    emitente: EmitenteBPeIn | EmitenteTAIn,
    dia: date,
    ambiente: str,
    raiz: str,
) -> None:
    """Alíquotas do ano (316, 321 e 326). O pedido não tem `gCompraGov` nem `gALCZFMCBS`: a compra governamental (347) não se
    aplica, e a CBS zero da área incentivada só passa até 28/02/2027, quando a NT ainda não pede o grupo. Dos municípios que
    ela combina, aqui se olha o do emitente; o resto fica com o autorizador. Depois disso o zero do excesso de sublimite
    está em `_conferir_simples`. Sem o cClassTrib na tabela não se sabe se a tributação é a regular: não confere."""
    classe = tabelas.classificacao(grupo.cClassTrib, dia)
    if grupo.gIBSCBS is None or classe is None:
        return
    municipio = emitente.enderEmit.cMun
    ha_incidencia = incidencia.ha_incidencia(dia)
    excesso = simples.excesso_sem_regime_regular(emitente.CRT, emitente.tpRegimeIBSCBS)

    def registrar(codigo: CodigoErro, *, item: int, grupo: str, **detalhe: object) -> None:
        erros.add(codigo, campo=f"{raiz}gIBSCBS.{grupo}", **detalhe)

    regras.conferir_aliquotas(
        registrar,
        1,
        grupo.gIBSCBS,
        regras.Contexto(
            emissao=dia,
            homologacao=ambiente != "producao",
            cmun_fg=municipio,
            cmun_emit=municipio,
            isuf_emit=None,
            cnpj_emit="",
            cnpj_dest=None,
            modelo="bpe",
        ),
        ROTULOS,
        regular=classe.trib_regular,
        alczfm=False,
        cbs_zero_cclass=None,
        cbs_zero=not ha_incidencia and (excesso or municipio in regras.AREA_INCENTIVADA),
        aliquota_padrao=classe.aliquota_padrao,
        fora=frozenset({"CBS"}) if excesso and ha_incidencia else frozenset(),
    )


def _conferir_simples(
    erros: Coletor,
    grupo: IbsCbsComSnIn,
    emitente: EmitenteBPeIn | EmitenteTAIn,
    dia: date,
    ambiente: str,
    raiz: str,
) -> None:
    """NT 2026.005 §6: grupos de cada CRT x regime (1100 a 1106), `gIBSCBS` exigido pelo CST (315) e a CBS zerada do excesso
    de sublimite (326), que na transição aceita também a alíquota de teste (NT 2027.001 v1.00, p. 3)."""
    crt, regime = emitente.CRT, emitente.tpRegimeIBSCBS
    homologacao = ambiente != "producao"
    simples.conferir_item(
        erros.add,
        grupo,
        crt=crt,
        regime=regime,
        emissao=dia,
        homologacao=homologacao,
        nt=NT_SN,
        campo=raiz.removesuffix("."),
    )
    g = grupo.gIBSCBS
    if g is None:
        cst = tabelas.cst(grupo.CST, dia)
        exigido = simples.exige_gibscbs(crt, regime, dia, homologacao=homologacao)
        if exigido and cst is not None and cst.exige_gibscbs:
            erros.regra(
                f"{raiz}gIBSCBS",
                f"{NT_SN} §6 (rejeição 315): o CST {grupo.CST} exige o grupo",
            )
    elif (
        simples.excesso_sem_regime_regular(crt, regime)
        and incidencia.ha_incidencia(dia)
        and g.gCBS.pCBS_ppm
    ):
        erros.regra(
            f"{raiz}gIBSCBS.gCBS.pCBS_ppm",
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
    raiz = onde or "imp.IBSCBS."
    dia = em_brasilia(dh_emissao).date()
    _conferir_simples(erros, comum, emitente, dia, ambiente, raiz)
    _conferir_aliquotas(erros, comum, emitente, dia, ambiente, raiz)
    return comum


__all__ = ["NT_SN", "conferir", "conferir_emitente", "no_nucleo"]
