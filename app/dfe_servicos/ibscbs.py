"""IBS e CBS do item e do total nos DF-e de serviço (`TTribNFAg`, `TTribNFGas`, `TTribNFCom`, `TTribBPe` e `TIBSCBSTot`).

Os leiautes (PL NT 2026.004 RTC 1.02 da NFAg e da NFGás; NT 2026.005 RTC SN 1.01 da NFCom e do BP-e) usam o mesmo
`DFeTiposBasicos_v1.00.xsd`: grupo `IBSCBS` por item (CST, cClassTrib, indDoacao, `gIBSCBS` do tipo `TCIBS` e
`gEstornoCred`; todos menos a NFGás têm também `gTribSN`) e o mesmo `IBSCBSTot`. Aqui ficam o pedido (tags + sufixo de unidade), a
soma com o sinal do item e a escrita no XML; as contas e exigências são as do módulo comum (`app.rtc.regras`), com os
rótulos das regras de cada documento.

`gIBSCBS` completo: diferimento, devolução e redução por ente (`gDif`, `gDevTrib`, `gRed`), `gALCZFMCBS` na CBS,
tributação regular (`gTribRegular`) e composição da compra governamental (`gTribCompraGov`). O Simples Nacional
(`gTribSN`) e o estorno de crédito (`gEstornoCred`) vão ao total quando algum item os tem. Os grupos comuns com a NF-e
são os de `app.rtc.grupos`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Literal

from lxml import etree
from pydantic import Field

from app.contrato_v2.tipos import Centavos, Estrito, Ppm
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.rtc import regras, tabelas
from app.rtc.grupos import (
    CbsSnIn,
    DevTribIn,
    DifIn,
    IbsMunIn,
    IbsSnIn,
    IbsUfIn,
    RedIn,
    TribCompraGovIn,
    TribRegularIn,
)
from app.tributario import incidencia


class AlcZfmCbsDFeIn(Estrito):
    """`gALCZFMCBS` do `TCIBS` (NT 2026.002): CBS de alíquota zero em área incentivada, com a efetiva sem a redução."""

    pAliqEfetRegCBS_ppm: Ppm
    vTribRegCBS_cents: Centavos


class CbsDfeIn(Estrito):
    pCBS_ppm: Ppm
    gDif: DifIn | None = None
    gDevTrib: DevTribIn | None = None
    gRed: RedIn | None = None
    gALCZFMCBS: AlcZfmCbsDFeIn | None = None
    vCBS_cents: Centavos


class GrupoIbsCbsDfeIn(Estrito):
    """`gIBSCBS` (`TCIBS`)."""

    vBC_cents: Centavos
    gIBSUF: IbsUfIn
    gIBSMun: IbsMunIn
    vIBS_cents: Centavos
    gCBS: CbsDfeIn
    gTribRegular: TribRegularIn | None = None
    gTribCompraGov: TribCompraGovIn | None = None


class TribSnDFeIn(Estrito):
    """`gTribSN` (`TTribSN` do `DFeTiposBasicos`: as duas parcelas opcionais)."""

    gIBSSN: IbsSnIn | None = None
    gCBSSN: CbsSnIn | None = None


class EstornoCredDFeIn(Estrito):
    vIBSEstCred_cents: Centavos
    vCBSEstCred_cents: Centavos


class IbsCbsDfeIn(Estrito):
    """Grupo `IBSCBS` do item (`TTribNFGas`). CST e cClassTrib vêm do cliente (ONB-010)."""

    CST: str = Field(pattern=r"^[0-9]{3}$")
    cClassTrib: str = Field(pattern=r"^[0-9]{6}$")
    indDoacao: Literal["1"] | None = None
    gIBSCBS: GrupoIbsCbsDfeIn | None = None
    gEstornoCred: EstornoCredDFeIn | None = None


class IbsCbsComSnIn(IbsCbsDfeIn):
    """`TTribNFAg`, `TTribNFCom` e `TTribBPe`: o da NFGás e o `gTribSN`."""

    gTribSN: TribSnDFeIn | None = None


class TotParcelaIn(Estrito):
    """Diferimento e devolução totais de um ente (`IBSCBSTot/gIBS/gIBSUF`, `.../gIBSMun` e `gCBS`)."""

    vDif_cents: Centavos = 0
    vDevTrib_cents: Centavos = 0


class TotSnIn(Estrito):
    vIBSSN_cents: Centavos
    vCBSSN_cents: Centavos


class TotEstornoIn(Estrito):
    vIBSEstCred_cents: Centavos
    vCBSEstCred_cents: Centavos


class IbsCbsTotDfeIn(Estrito):
    """`IBSCBSTot` informado. `vDif` e `vDevTrib` ausentes valem zero; `gTribSN` e `gEstornoCred` só quando há item."""

    vBCIBSCBS_cents: Centavos
    vIBSUF_cents: Centavos
    vIBSMun_cents: Centavos
    vIBS_cents: Centavos
    vCBS_cents: Centavos
    gIBSUF: TotParcelaIn = TotParcelaIn()
    gIBSMun: TotParcelaIn = TotParcelaIn()
    gCBS: TotParcelaIn = TotParcelaIn()
    gTribSN: TotSnIn | None = None
    gEstornoCred: TotEstornoIn | None = None


@dataclass(frozen=True, slots=True)
class TotaisIbsCbs:
    vBC: int = 0
    vIBSUF: int = 0
    vIBSMun: int = 0
    vIBS: int = 0
    vCBS: int = 0
    #: (vDif, vDevTrib) de cada ente.
    uf: tuple[int, int] = (0, 0)
    mun: tuple[int, int] = (0, 0)
    cbs: tuple[int, int] = (0, 0)
    #: (vIBSSN, vCBSSN) e (vIBSEstCred, vCBSEstCred), quando algum item tem o grupo.
    sn: tuple[int, int] | None = None
    estorno: tuple[int, int] | None = None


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
    return regras.valor_da_conta(base_cents, ppm)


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


#: Regime do cadastro em que a CBS zero de 2027 é recusada na NFAg e na NFGás, e a saída de cada um.
_SEM_CBS_ZERO = {
    "1": "Simples Nacional (CRT 1): a nota técnica não dá alíquota zero ao Simples; omita o gIBSCBS, que não é exigido dele "
    "(rejeição 315), ou informe a alíquota vigente se optou pelo regime regular",
    "3": "regime normal (CRT 3): informe a alíquota vigente",
    "4": "MEI (CRT 4): a nota técnica não dá alíquota zero ao MEI; omita o gIBSCBS, que não é exigido dele (rejeição 315)",
}


def cbs_zero_pelo_cadastro(
    contexto: regras.Contexto, rotulos: regras.Rotulos, ibscbs: IbsCbsDfeIn, crt: str | None
) -> tuple[bool | None, regras.Rotulos]:
    """CBS zero de 01/01/2027 em diante no documento cujo leiaute não traz o CRT (NFAg e NFGás): se é aceita e os rótulos da recusa.

    A NT 2026.004 v1.02 §3 (rejeição 326) exige a alíquota vigente e só dá três exceções: tributação regular, `gALCZFMCBS` e
    compra da União. O Simples só aparece na dispensa do `gIBSCBS` (rejeição 315). `crt` é o do cadastro fiscal
    (`app.dfe_servicos.regime_cadastro`): com 1, 3 ou 4 o zero é recusado; com 2 ele passa por analogia com a NFCom (NT
    2026.005 §6, excesso de sublimite); sem regime afirmado, passa porque dúvida não recusa. Os dois que passam saem com o
    aviso `CBS_ZERO_SEM_REGRA`. Outro número que não o vigente continua recusado, e até 2026 vale a condição da NT 2026.002
    (`None`).

    O começo não mudou com o adiamento: a regra é "VÁLIDA A PARTIR de 2027", e a NT 2027.001 v1.00, p. 3, só acrescenta a
    alíquota de 2026 (0,9%) às aceitas até 28/02/2027. Zero não está na lista, a não ser na área incentivada da regra de 2026.
    """
    if contexto.emissao < incidencia.INICIO_PREVISTO_NA_LEI:
        return None, rotulos
    if crt not in _SEM_CBS_ZERO:
        return True, rotulos
    if ibscbs.gIBSCBS is not None and ibscbs.gIBSCBS.gCBS.pCBS_ppm == 0:
        texto = (
            f"{rotulos.regra['aliquota.CBS']}; o cadastro fiscal diz {_SEM_CBS_ZERO[crt]}. Se o cadastro está errado, "
            "corrija-o em PUT /v1/me/config-fiscal"
        )
        rotulos = replace(rotulos, regra={**rotulos.regra, "aliquota.CBS": texto})
    return None, rotulos


def conferir_item(
    erros: Coletor,
    item: int,
    ibscbs: IbsCbsDfeIn,
    *,
    contexto: regras.Contexto,
    rotulos: regras.Rotulos,
    cbs_zero_cclass: bool | None = None,
    cbs_zero: bool | None = None,
    cbs_so_zero: bool = False,
    exige_gibscbs: bool = False,
) -> None:
    """Classificação, indicadores do CST e do cClassTrib, doação e todas as regras do `gIBSCBS` do item
    (`app.rtc.regras`). `cbs_zero_cclass`: o indicador de CBS zero em ZFM/ALC do cClass do item. `cbs_zero` e
    `cbs_so_zero`: a CBS zero que a norma do documento aceita, ou exige desde 01/03/2027, pelo emitente. `exige_gibscbs`: o CRT do
    emitente, no documento que o traz, sujeita ao `gIBSCBS` exigido pelo CST."""
    g = ibscbs.gIBSCBS
    regras.conferir_classificacao(
        erros.add,
        item,
        cst=ibscbs.CST,
        c_class_trib=ibscbs.cClassTrib,
        regular=g.gTribRegular if g is not None else None,
        emissao=contexto.emissao,
        rotulos=rotulos,
        modelo=contexto.modelo,
    )
    regras.conferir_indicadores(erros.add, item, ibscbs, contexto, rotulos)
    regras.conferir_doacao(
        erros.add, item, doacao=ibscbs.indDoacao is not None, contexto=contexto, rotulos=rotulos
    )
    if g is not None:
        regras.conferir_gibscbs(
            erros.add,
            item,
            g,
            contexto,
            rotulos,
            cst=ibscbs.CST,
            c_class_trib=ibscbs.cClassTrib,
            cbs_zero_cclass=cbs_zero_cclass,
            cbs_zero=cbs_zero,
            cbs_so_zero=cbs_so_zero,
        )
    elif exige_gibscbs:
        cst = tabelas.cst(ibscbs.CST, contexto.emissao)
        if cst is not None and cst.exige_gibscbs:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=item,
                grupo="gIBSCBS",
                regra=rotulos.regra["cst_exige_gibscbs"],
            )


def _par(valores: Iterable[tuple[int, int]]) -> tuple[int, int] | None:
    lista = list(valores)
    if not lista:
        return None
    return sum(a for a, _ in lista), sum(b for _, b in lista)


def _dif_dev(sinal: int, parcela: IbsUfIn | IbsMunIn | CbsDfeIn) -> tuple[int, int]:
    return (
        sinal * (parcela.gDif.vDif_cents if parcela.gDif is not None else 0),
        sinal * (parcela.gDevTrib.vDevTrib_cents if parcela.gDevTrib is not None else 0),
    )


def somar(itens: Iterable[tuple[int, IbsCbsDfeIn]]) -> TotaisIbsCbs:
    """Totais pela soma dos itens com o sinal de cada um (cClass de dedução e `indDevolucao` subtraem, §7.6).

    O sinal vale para todas as parcelas, como já valia para `vBC`: o item que deduz desfaz também o diferimento e a
    devolução que carrega.
    """
    lista = list(itens)
    grupos = [(sinal, g.gIBSCBS) for sinal, g in lista if g.gIBSCBS is not None]
    sn = [
        (
            sinal * (g.gTribSN.gIBSSN.vIBSSN_cents if g.gTribSN.gIBSSN is not None else 0),
            sinal * (g.gTribSN.gCBSSN.vCBSSN_cents if g.gTribSN.gCBSSN is not None else 0),
        )
        for sinal, g in lista
        if isinstance(g, IbsCbsComSnIn) and g.gTribSN is not None
    ]
    estorno = [
        (sinal * g.gEstornoCred.vIBSEstCred_cents, sinal * g.gEstornoCred.vCBSEstCred_cents)
        for sinal, g in lista
        if g.gEstornoCred is not None
    ]
    zero = (0, 0)
    return TotaisIbsCbs(
        vBC=sum(s * g.vBC_cents for s, g in grupos),
        vIBSUF=sum(s * g.gIBSUF.vIBSUF_cents for s, g in grupos),
        vIBSMun=sum(s * g.gIBSMun.vIBSMun_cents for s, g in grupos),
        vIBS=sum(s * g.vIBS_cents for s, g in grupos),
        vCBS=sum(s * g.gCBS.vCBS_cents for s, g in grupos),
        uf=_par(_dif_dev(s, g.gIBSUF) for s, g in grupos) or zero,
        mun=_par(_dif_dev(s, g.gIBSMun) for s, g in grupos) or zero,
        cbs=_par(_dif_dev(s, g.gCBS) for s, g in grupos) or zero,
        sn=_par(sn),
        estorno=_par(estorno),
    )


def pares_total(
    informado: IbsCbsTotDfeIn, totais: TotaisIbsCbs
) -> list[tuple[str, int | None, int]]:
    """(tag, informado, calculado) do `IBSCBSTot`, para a conferência do total."""
    pares: list[tuple[str, int | None, int]] = [
        ("IBSCBSTot.vBCIBSCBS_cents", informado.vBCIBSCBS_cents, totais.vBC),
        ("IBSCBSTot.vIBSUF_cents", informado.vIBSUF_cents, totais.vIBSUF),
        ("IBSCBSTot.vIBSMun_cents", informado.vIBSMun_cents, totais.vIBSMun),
        ("IBSCBSTot.vIBS_cents", informado.vIBS_cents, totais.vIBS),
        ("IBSCBSTot.vCBS_cents", informado.vCBS_cents, totais.vCBS),
    ]
    for tag, parcela, (dif, dev) in (
        ("gIBSUF", informado.gIBSUF, totais.uf),
        ("gIBSMun", informado.gIBSMun, totais.mun),
        ("gCBS", informado.gCBS, totais.cbs),
    ):
        pares += [
            (f"IBSCBSTot.{tag}.vDif_cents", parcela.vDif_cents, dif),
            (f"IBSCBSTot.{tag}.vDevTrib_cents", parcela.vDevTrib_cents, dev),
        ]
    sn, estorno = informado.gTribSN, informado.gEstornoCred
    if totais.sn is not None or sn is not None:
        calc = totais.sn or (0, 0)
        pares += [
            ("IBSCBSTot.gTribSN.vIBSSN_cents", sn.vIBSSN_cents if sn else None, calc[0]),
            ("IBSCBSTot.gTribSN.vCBSSN_cents", sn.vCBSSN_cents if sn else None, calc[1]),
        ]
    if totais.estorno is not None or estorno is not None:
        calc = totais.estorno or (0, 0)
        pares += [
            (
                "IBSCBSTot.gEstornoCred.vIBSEstCred_cents",
                estorno.vIBSEstCred_cents if estorno else None,
                calc[0],
            ),
            (
                "IBSCBSTot.gEstornoCred.vCBSEstCred_cents",
                estorno.vCBSEstCred_cents if estorno else None,
                calc[1],
            ),
        ]
    return pares


def contexto(
    *,
    emissao: date,
    ambiente: str,
    cmun_fg: str,
    cmun_emit: str,
    isuf_emit: str | None,
    cnpj_emit: str,
    cnpj_dest: str | None,
    compra_gov: regras.CompraGov | None = None,
    modelo: str | None = None,
) -> regras.Contexto:
    """Contexto das regras; simulação responde como homologação (`app.core.ambiente`)."""
    return regras.Contexto(
        emissao=emissao,
        homologacao=ambiente != "producao",
        cmun_fg=cmun_fg,
        cmun_emit=cmun_emit,
        isuf_emit=isuf_emit,
        cnpj_emit=cnpj_emit,
        cnpj_dest=cnpj_dest,
        compra_gov=compra_gov,
        modelo=modelo,
    )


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


def _parcela(pai: etree._Element, tag: str, sufixo: str, aliquota: int, valor: int, g) -> None:
    """`gIBSUF`/`gIBSMun`/`gCBS` na ordem do `TCIBS`: alíquota, gDif, gDevTrib, gRed, (gALCZFMCBS), valor."""
    grupo = _sub(pai, tag)
    _sub(grupo, f"p{sufixo}", percentual(aliquota))
    if g.gDif is not None:
        dif = _sub(grupo, "gDif")
        _sub(dif, "pDif", percentual(g.gDif.pDif_ppm))
        _sub(dif, "vDif", moeda(g.gDif.vDif_cents))
    if g.gDevTrib is not None:
        dev = _sub(grupo, "gDevTrib")
        if g.gDevTrib.pDevTrib_ppm is not None:
            _sub(dev, "pDevTrib", percentual(g.gDevTrib.pDevTrib_ppm))
        _sub(dev, "vDevTrib", moeda(g.gDevTrib.vDevTrib_cents))
    if g.gRed is not None:
        red = _sub(grupo, "gRed")
        _sub(red, "pRedAliq", percentual(g.gRed.pRedAliq_ppm))
        _sub(red, "pAliqEfet", percentual(g.gRed.pAliqEfet_ppm))
    alc = getattr(g, "gALCZFMCBS", None)
    if alc is not None:
        a = _sub(grupo, "gALCZFMCBS")
        _sub(a, "pAliqEfetRegCBS", percentual(alc.pAliqEfetRegCBS_ppm))
        _sub(a, "vTribRegCBS", moeda(alc.vTribRegCBS_cents))
    _sub(grupo, f"v{sufixo}", moeda(valor))


def _campos(pai: etree._Element, tag: str, grupo) -> None:
    """Grupo plano na ordem em que o modelo declara os campos (a do XSD), com a unidade do sufixo."""
    g = _sub(pai, tag)
    for nome in type(grupo).model_fields:
        valor = getattr(grupo, nome)
        if nome.endswith("_cents"):
            _sub(g, nome.removesuffix("_cents"), moeda(valor))
        elif nome.endswith("_ppm"):
            _sub(g, nome.removesuffix("_ppm"), percentual(valor))
        else:
            _sub(g, nome, valor)


def escrever_item(imposto: etree._Element, ibscbs: IbsCbsDfeIn) -> None:
    grupo = _sub(imposto, "IBSCBS")
    _sub(grupo, "CST", ibscbs.CST)
    _sub(grupo, "cClassTrib", ibscbs.cClassTrib)
    if ibscbs.indDoacao is not None:
        _sub(grupo, "indDoacao", ibscbs.indDoacao)
    g = ibscbs.gIBSCBS
    if g is not None:
        valores = _sub(grupo, "gIBSCBS")
        _sub(valores, "vBC", moeda(g.vBC_cents))
        _parcela(valores, "gIBSUF", "IBSUF", g.gIBSUF.pIBSUF_ppm, g.gIBSUF.vIBSUF_cents, g.gIBSUF)
        _parcela(
            valores, "gIBSMun", "IBSMun", g.gIBSMun.pIBSMun_ppm, g.gIBSMun.vIBSMun_cents, g.gIBSMun
        )
        _sub(valores, "vIBS", moeda(g.vIBS_cents))
        _parcela(valores, "gCBS", "CBS", g.gCBS.pCBS_ppm, g.gCBS.vCBS_cents, g.gCBS)
        if g.gTribRegular is not None:
            _campos(valores, "gTribRegular", g.gTribRegular)
        if g.gTribCompraGov is not None:
            _campos(valores, "gTribCompraGov", g.gTribCompraGov)
    sn = ibscbs.gTribSN if isinstance(ibscbs, IbsCbsComSnIn) else None
    if sn is not None:
        simples = _sub(grupo, "gTribSN")
        for tag, par in (("gIBSSN", sn.gIBSSN), ("gCBSSN", sn.gCBSSN)):
            if par is not None:
                _campos(simples, tag, par)
    if ibscbs.gEstornoCred is not None:
        _campos(grupo, "gEstornoCred", ibscbs.gEstornoCred)


def escrever_total(total: etree._Element, totais: TotaisIbsCbs) -> None:
    """`IBSCBSTot` (obrigatório nos dois leiautes)."""
    grupo = _sub(total, "IBSCBSTot")
    _sub(grupo, "vBCIBSCBS", moeda(totais.vBC))
    g_ibs = _sub(grupo, "gIBS")
    for tag, (dif, dev), valor in (
        ("gIBSUF", totais.uf, totais.vIBSUF),
        ("gIBSMun", totais.mun, totais.vIBSMun),
    ):
        parcela = _sub(g_ibs, tag)
        _sub(parcela, "vDif", moeda(dif))
        _sub(parcela, "vDevTrib", moeda(dev))
        _sub(parcela, f"v{tag[1:]}", moeda(valor))
    _sub(g_ibs, "vIBS", moeda(totais.vIBS))
    g_cbs = _sub(grupo, "gCBS")
    _sub(g_cbs, "vDif", moeda(totais.cbs[0]))
    _sub(g_cbs, "vDevTrib", moeda(totais.cbs[1]))
    _sub(g_cbs, "vCBS", moeda(totais.vCBS))
    for tag, par, nomes in (
        ("gTribSN", totais.sn, ("vIBSSN", "vCBSSN")),
        ("gEstornoCred", totais.estorno, ("vIBSEstCred", "vCBSEstCred")),
    ):
        if par is not None:
            g = _sub(grupo, tag)
            _sub(g, nomes[0], moeda(par[0]))
            _sub(g, nomes[1], moeda(par[1]))


__all__ = [
    "AlcZfmCbsDFeIn",
    "CbsDfeIn",
    "Coletor",
    "EstornoCredDFeIn",
    "GrupoIbsCbsDfeIn",
    "IbsCbsComSnIn",
    "IbsCbsDfeIn",
    "IbsCbsTotDfeIn",
    "TotSnIn",
    "TotaisIbsCbs",
    "TribSnDFeIn",
    "aritmetica",
    "calculado",
    "conferir_item",
    "contexto",
    "escrever_item",
    "escrever_total",
    "moeda",
    "pares_total",
    "percentual",
    "somar",
]
