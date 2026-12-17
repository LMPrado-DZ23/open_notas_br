"""IBS e CBS no CT-e (grupo `imp/IBSCBS`, tipo `TTribCTe` do `DFeTiposBasicos_v1.00.xsd`).

Fontes: NT CT-e 2025.001 v1.14b (`sources/oficiais/insumos-2026-12-03/cte/notas-tecnicas/`), §3 (leiaute), §5
(regras do IBS/CBS) e §7 (`vTotDFe`); NT CT-e 2026.004 v1.02 (`sources/oficiais/cte-nt-2026-004-2026-12-14/`), §3
(alíquotas por ano, exceção da homologação) e §4 (`vTotDFe`); alíquotas da LC 214/2025 pelo motor tributário
(`app.tributario.reforma`).

**Tudo vem do pedido.** CST, `cClassTrib`, base, alíquotas e valores são informados pelo chamador; aqui eles são
**conferidos** com as contas que a NT manda conferir (tolerância de R$ 0,01 onde a NT a dá):

| Regra (cStat) | Conferência |
|---|---|
| 390, 392, 394 | `pAliqEfet` = alíquota x (1 - `pRedAliq`/100) quando há `gRed` (sem compra governamental) |
| 320, 325, 329 | `vDif` = `vBC` x alíquota/100 x `pDif`/100 |
| 395, 396, 397 | `vDif` + `vDevTrib` não passa de `vBC` x alíquota/100 |
| 318, 323, 327 | valor = `vBC` x alíquota/100 - `vDif` - `vDevTrib` |
| 317 | `vIBS` = `vIBSUF` + `vIBSMun` |
| 333, 334, 335 | tributação regular: valor = `vBC` x alíquota efetiva regular/100 |
| 316, 321, 326 | alíquota do ano da emissão pelo motor (LC 214/25, arts. 343, 344 e 346), ou zero |

"Alíquota" é a efetiva (`pAliqEfet`) quando há `gRed` (Observação 2 das regras). Na 316/321/326 o zero é aceito
porque as exceções que o permitem (indicador de tributação regular do `cClassTrib`, ZFM/ALC) dependem de tabela que
o repositório não versiona; ano sem alíquota fixada em lei (CBS de 2027 em diante, IBS de 2029 em diante) não é
conferido. Ficam com o autorizador as regras que dependem da tabela de CST/`cClassTrib` (311 a 315, 319, 324, 328,
366 a 369, 381 a 391, 393, 303, 304, 330, 322, 1056, 1057). Compras governamentais (`gCompraGov`,
`gTribCompraGov`) e o grupo `gALCZFMCBS` não são montados por este motor.

Simples Nacional: NT CT-e 2026.005 SN v1.01 (`sources/oficiais/cte-nts-2026-12-15/`, implantada em 14/12/2026), §4
(regras 1090 a 1092 do `tpRegimeIBSCBS`) e §6 (regras 1100 a 1107: quais grupos, `gIBSCBS` e `gTribSN`, cada combinação
de CRT e regime leva). Os valores de `gIBSSN`/`gCBSSN` são alíquota efetiva e valor do regime: a NT não dá conta
para conferir. As regras 1108 e 1109 são da compra governamental, que este motor não monta.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from lxml import etree

from app.cte.comum import TOLERANCIA, sub
from app.tributario.reforma import AliquotaNaoFixadaEmLei, aliquota_cbs, ibs_por_ente

NT = "NT CT-e 2025.001 v1.14b"
#: Precisão de `TDec_0302_04RTC` (alíquotas e percentuais do IBS/CBS): até 4 casas.
CASAS_PERCENTUAL = 4
PRECISAO_ALIQUOTA = Decimal("0.0001")


def valor_rtc(valor: Decimal, campo: str) -> str:
    """`TDec1302RTC`: 2 casas, sem arredondar."""
    if not valor.is_finite() or valor < 0:
        raise ValueError(f"{campo}: valor inválido para o leiaute ({valor})")
    if int(valor.as_tuple().exponent) < -2:
        raise ValueError(f"{campo}: no máximo 2 casas decimais (recebido {valor})")
    return f"{valor:.2f}"


def percentual_rtc(valor: Decimal, campo: str) -> str:
    """`TDec_0302_04RTC`: 2 a 4 casas, sem arredondar."""
    if not valor.is_finite() or valor < 0:
        raise ValueError(f"{campo}: percentual inválido para o leiaute ({valor})")
    casas = max(2, -int(valor.as_tuple().exponent))
    if casas > CASAS_PERCENTUAL:
        raise ValueError(f"{campo}: no máximo 4 casas decimais (recebido {valor})")
    return f"{valor:.{casas}f}"


@dataclass(frozen=True, slots=True)
class Diferimento:
    percentual: Decimal
    valor: Decimal


@dataclass(frozen=True, slots=True)
class Devolucao:
    valor: Decimal
    percentual: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ReducaoAliquota:
    percentual: Decimal
    aliquota_efetiva: Decimal


@dataclass(frozen=True, slots=True)
class Parcela:
    """`gIBSUF`, `gIBSMun` ou `gCBS`: alíquota, diferimento, devolução, redução e valor."""

    aliquota: Decimal
    valor: Decimal
    diferimento: Diferimento | None = None
    devolucao: Devolucao | None = None
    reducao: ReducaoAliquota | None = None

    @property
    def aliquota_aplicada(self) -> Decimal:
        """A efetiva quando há `gRed` (Observação 2 das regras 013, 014, 021, 022, 028 e 029)."""
        return self.reducao.aliquota_efetiva if self.reducao is not None else self.aliquota


@dataclass(frozen=True, slots=True)
class TributacaoRegular:
    """`gTribRegular`: como seria a tributação sem a condição resolutória/suspensiva."""

    cst: str
    c_class_trib: str
    aliquota_ibs_uf: Decimal
    valor_ibs_uf: Decimal
    aliquota_ibs_mun: Decimal
    valor_ibs_mun: Decimal
    aliquota_cbs: Decimal
    valor_cbs: Decimal


@dataclass(frozen=True, slots=True)
class ValoresIbsCbs:
    """`gIBSCBS`."""

    base: Decimal
    ibs_uf: Parcela
    ibs_mun: Parcela
    valor_ibs: Decimal
    cbs: Parcela
    tributacao_regular: TributacaoRegular | None = None


@dataclass(frozen=True, slots=True)
class SimplesNacional:
    """`gTribSN`: alíquota e valor do IBS e da CBS do Simples Nacional, cada par opcional."""

    aliquota_ibs: Decimal | None = None
    valor_ibs: Decimal | None = None
    aliquota_cbs: Decimal | None = None
    valor_cbs: Decimal | None = None


@dataclass(frozen=True, slots=True)
class EstornoCredito:
    valor_ibs: Decimal
    valor_cbs: Decimal


@dataclass(frozen=True, slots=True)
class IbsCbs:
    cst: str
    c_class_trib: str
    #: `indDoacao` (só o valor "1" existe no XSD).
    doacao: bool = False
    valores: ValoresIbsCbs | None = None
    simples: SimplesNacional | None = None
    estorno: EstornoCredito | None = None

    @property
    def valor_ibs(self) -> Decimal:
        return self.valores.valor_ibs if self.valores is not None else Decimal(0)

    @property
    def valor_cbs(self) -> Decimal:
        return self.valores.cbs.valor if self.valores is not None else Decimal(0)


@dataclass(frozen=True, slots=True)
class TotalParcela:
    """`gIBSUF`, `gIBSMun` ou `gCBS` do `IBSCBSTot`: diferimento, devolução e valor somados dos itens."""

    diferimento: Decimal
    devolucao: Decimal
    valor: Decimal

    @classmethod
    def somar(cls, parcelas: Sequence[Parcela]) -> TotalParcela:
        return cls(
            diferimento=sum((p.diferimento.valor for p in parcelas if p.diferimento), Decimal(0)),
            devolucao=sum((p.devolucao.valor for p in parcelas if p.devolucao), Decimal(0)),
            valor=sum((p.valor for p in parcelas), Decimal(0)),
        )


@dataclass(frozen=True, slots=True)
class TotaisIbsCbs:
    """`total/IBSCBSTot` do CT-e Simplificado (`TIBSCBSTot` do `DFeTiposBasicos_v1.00.xsd`).

    É a **soma** do que os itens (`det/IBSCBS`) declaram, como mandam a NT CT-e 2026.004 v1.02 §8 (regras 003 a 014:
    rejeições 350 a 359, 305 e 306; o 009/356 diz que o `vIBS` é `vIBSUF + vIBSMun`) e a NT CT-e 2026.005 SN v1.01 §7
    (`gTribSN`, 1110 a 1112). O grupo só existe se algum item tem IBS/CBS (001/002: 348 e 349), e o `gEstornoCred` só
    se algum item o tem (013/014).
    """

    base: Decimal
    ibs_uf: TotalParcela
    ibs_mun: TotalParcela
    cbs: TotalParcela
    #: `gTribSN`: (`vIBSSN`, `vCBSSN`), presente se algum item tem `gTribSN` (NT 2026.005 §7, 1110).
    simples: tuple[Decimal, Decimal] | None = None
    estorno: EstornoCredito | None = None

    @property
    def valor_ibs(self) -> Decimal:
        return self.ibs_uf.valor + self.ibs_mun.valor

    @classmethod
    def somar(cls, tributos: Sequence[IbsCbs]) -> TotaisIbsCbs:
        valores = [t.valores for t in tributos if t.valores is not None]
        simples = [t.simples for t in tributos if t.simples is not None]
        estornos = [t.estorno for t in tributos if t.estorno is not None]
        return cls(
            base=sum((v.base for v in valores), Decimal(0)),
            ibs_uf=TotalParcela.somar([v.ibs_uf for v in valores]),
            ibs_mun=TotalParcela.somar([v.ibs_mun for v in valores]),
            cbs=TotalParcela.somar([v.cbs for v in valores]),
            simples=(
                (
                    sum((s.valor_ibs or Decimal(0) for s in simples), Decimal(0)),
                    sum((s.valor_cbs or Decimal(0) for s in simples), Decimal(0)),
                )
                if simples
                else None
            ),
            estorno=(
                EstornoCredito(
                    valor_ibs=sum((e.valor_ibs for e in estornos), Decimal(0)),
                    valor_cbs=sum((e.valor_cbs for e in estornos), Decimal(0)),
                )
                if estornos
                else None
            ),
        )

    def xml(self, total: etree._Element) -> None:
        """Cria `IBSCBSTot` em `total`, na ordem do `TIBSCBSTot`."""
        grupo = sub(total, "IBSCBSTot")
        sub(grupo, "vBCIBSCBS", valor_rtc(self.base, "IBSCBSTot/vBCIBSCBS"))
        g_ibs = sub(grupo, "gIBS")
        for tag, sufixo, parcela in (
            ("gIBSUF", "IBSUF", self.ibs_uf),
            ("gIBSMun", "IBSMun", self.ibs_mun),
        ):
            el = sub(g_ibs, tag)
            sub(el, "vDif", valor_rtc(parcela.diferimento, f"IBSCBSTot/{tag}/vDif"))
            sub(el, "vDevTrib", valor_rtc(parcela.devolucao, f"IBSCBSTot/{tag}/vDevTrib"))
            sub(el, f"v{sufixo}", valor_rtc(parcela.valor, f"IBSCBSTot/{tag}/v{sufixo}"))
        sub(g_ibs, "vIBS", valor_rtc(self.valor_ibs, "IBSCBSTot/gIBS/vIBS"))
        g_cbs = sub(grupo, "gCBS")
        sub(g_cbs, "vDif", valor_rtc(self.cbs.diferimento, "IBSCBSTot/gCBS/vDif"))
        sub(g_cbs, "vDevTrib", valor_rtc(self.cbs.devolucao, "IBSCBSTot/gCBS/vDevTrib"))
        sub(g_cbs, "vCBS", valor_rtc(self.cbs.valor, "IBSCBSTot/gCBS/vCBS"))
        if self.simples is not None:
            sn = sub(grupo, "gTribSN")
            sub(sn, "vIBSSN", valor_rtc(self.simples[0], "IBSCBSTot/gTribSN/vIBSSN"))
            sub(sn, "vCBSSN", valor_rtc(self.simples[1], "IBSCBSTot/gTribSN/vCBSSN"))
        if self.estorno is not None:
            est = sub(grupo, "gEstornoCred")
            sub(est, "vIBSEstCred", valor_rtc(self.estorno.valor_ibs, "IBSCBSTot/vIBSEstCred"))
            sub(est, "vCBSEstCred", valor_rtc(self.estorno.valor_cbs, "IBSCBSTot/vCBSEstCred"))


# ---------------------------------------------------------------------------
# Regras
# ---------------------------------------------------------------------------


def _conferir_parcela(
    base: Decimal, parcela: Parcela, *, nome: str, regras: dict[str, str]
) -> None:
    if parcela.reducao is not None:
        esperado = parcela.aliquota * (1 - parcela.reducao.percentual / Decimal(100))
        if abs(esperado - parcela.reducao.aliquota_efetiva) > PRECISAO_ALIQUOTA:
            raise ValueError(
                f"{NT}, rejeição {regras['efetiva']}: alíquota efetiva de {nome} "
                f"({parcela.reducao.aliquota_efetiva}) difere de alíquota x (1 - redução/100) ({esperado})"
            )
    bruto = base * parcela.aliquota_aplicada / Decimal(100)
    diferido = Decimal(0)
    if parcela.diferimento is not None:
        diferido = parcela.diferimento.valor
        esperado = bruto * parcela.diferimento.percentual / Decimal(100)
        if abs(esperado - diferido) > TOLERANCIA:
            raise ValueError(
                f"{NT}, rejeição {regras['diferimento']}: diferimento de {nome} ({diferido}) difere do "
                f"calculado ({esperado})"
            )
    devolvido = parcela.devolucao.valor if parcela.devolucao is not None else Decimal(0)
    if diferido + devolvido > bruto + TOLERANCIA:
        raise ValueError(
            f"{NT}, rejeição {regras['negativo']}: diferimento + devolução de {nome} ({diferido + devolvido}) "
            f"supera base x alíquota ({bruto}); o valor resultaria negativo"
        )
    esperado = bruto - diferido - devolvido
    if abs(esperado - parcela.valor) > TOLERANCIA:
        raise ValueError(
            f"{NT}, rejeição {regras['valor']}: valor de {nome} ({parcela.valor}) difere do calculado "
            f"({esperado})"
        )


def _aliquotas_do_ano(emissao: date, *, homologacao: bool) -> dict[str, set[Decimal]] | None:
    """Alíquotas aceitas na regra 316/321/326 para o ano; `None` quando a lei não fixa número."""
    anos = [emissao.year]
    # NT 2026.004 §3: em 2026, a homologação aceita também as alíquotas de 2027.
    if homologacao and emissao.year == 2026:
        anos.append(2027)
    aceitas: dict[str, set[Decimal]] = {
        "uf": {Decimal(0)},
        "mun": {Decimal(0)},
        "cbs": {Decimal(0)},
    }
    for ano in anos:
        try:
            partes = ibs_por_ente(ano)
        except AliquotaNaoFixadaEmLei:
            return None
        aceitas["uf"].add(partes["estadual"])
        aceitas["mun"].add(partes["municipal"])
    try:
        aceitas["cbs"].add(aliquota_cbs(emissao.year).valor)
    except AliquotaNaoFixadaEmLei:
        return None
    return aceitas


def _conferir_aliquotas(valores: ValoresIbsCbs, *, emissao: date, homologacao: bool) -> None:
    aceitas = _aliquotas_do_ano(emissao, homologacao=homologacao)
    if aceitas is None:
        return
    for chave, regra, nome, aliquota in (
        ("uf", "316", "IBS da UF", valores.ibs_uf.aliquota),
        ("mun", "321", "IBS do município", valores.ibs_mun.aliquota),
        ("cbs", "326", "CBS", valores.cbs.aliquota),
    ):
        if not any(aliquota == valida for valida in aceitas[chave]):
            raise ValueError(
                f"{NT}, rejeição {regra}: alíquota de {nome} ({aliquota}) não é a da LC 214/2025 para "
                f"{emissao.year} ({', '.join(str(v) for v in sorted(aceitas[chave]))})"
            )


def validar(ibscbs: IbsCbs, *, emissao: date, homologacao: bool) -> None:
    """Confere o grupo; levanta `ValueError` com a regra e o cStat da NT."""
    valores = ibscbs.valores
    if valores is None:
        return
    _conferir_aliquotas(valores, emissao=emissao, homologacao=homologacao)
    _conferir_parcela(
        valores.base,
        valores.ibs_uf,
        nome="IBS da UF",
        regras={"efetiva": "390", "diferimento": "320", "negativo": "395", "valor": "318"},
    )
    _conferir_parcela(
        valores.base,
        valores.ibs_mun,
        nome="IBS do município",
        regras={"efetiva": "392", "diferimento": "325", "negativo": "396", "valor": "323"},
    )
    _conferir_parcela(
        valores.base,
        valores.cbs,
        nome="CBS",
        regras={"efetiva": "394", "diferimento": "329", "negativo": "397", "valor": "327"},
    )
    if valores.valor_ibs != valores.ibs_uf.valor + valores.ibs_mun.valor:
        raise ValueError(
            f"{NT}, rejeição 317: vIBS ({valores.valor_ibs}) difere de vIBSUF + vIBSMun "
            f"({valores.ibs_uf.valor + valores.ibs_mun.valor})"
        )
    regular = valores.tributacao_regular
    if regular is None:
        return
    for regra, nome, aliquota, valor in (
        ("333", "IBS da UF", regular.aliquota_ibs_uf, regular.valor_ibs_uf),
        ("334", "IBS do município", regular.aliquota_ibs_mun, regular.valor_ibs_mun),
        ("335", "CBS", regular.aliquota_cbs, regular.valor_cbs),
    ):
        esperado = valores.base * aliquota / Decimal(100)
        if abs(esperado - valor) > TOLERANCIA:
            raise ValueError(
                f"{NT}, rejeição {regra}: tributação regular de {nome} ({valor}) difere do calculado ({esperado})"
            )


NT_SN = "NT CT-e 2026.005 SN v1.01"


def validar_regime(ibscbs: IbsCbs | None, *, crt: str, regime: str | None) -> None:
    """`tpRegimeIBSCBS` x CRT (§4) e os grupos que cada caso leva (§6), quando o grupo IBSCBS é informado."""
    if crt in ("1", "2") and regime not in (None, "1"):
        raise ValueError(
            f"{NT_SN}, rejeição 1090: tpRegimeIBSCBS de optante do Simples só pode ser 1"
        )
    if crt == "3" and regime not in (None, "2", "3", "4"):
        raise ValueError(
            f"{NT_SN}, rejeição 1091: tpRegimeIBSCBS do regime normal só pode ser 2, 3 ou 4"
        )
    if crt == "4" and regime is not None:
        raise ValueError(f"{NT_SN}, rejeição 1092: tpRegimeIBSCBS não deve ser informado para MEI")
    if ibscbs is None:
        return
    valores, simples = ibscbs.valores, ibscbs.simples
    if simples is not None:
        # O XML só leva gIBSSN/gCBSSN com alíquota **e** valor: um par pela metade sairia omitido e a
        # conferência dos grupos obrigatórios o daria por presente.
        for tributo, aliquota_sn, valor_sn in (
            ("IBS", simples.aliquota_ibs, simples.valor_ibs),
            ("CBS", simples.aliquota_cbs, simples.valor_cbs),
        ):
            if (aliquota_sn is None) != (valor_sn is None):
                raise ValueError(
                    f"{NT_SN}: g{tributo}SN exige alíquota e valor juntos (p{tributo}SN e v{tributo}SN)"
                )
    tem_ibs_sn = simples is not None and simples.aliquota_ibs is not None
    tem_cbs_sn = simples is not None and simples.aliquota_cbs is not None
    if crt == "4" and (valores is not None or simples is not None):
        raise ValueError(
            f"{NT_SN}, rejeição 1107: gIBSCBS e gTribSN não devem ser informados para MEI"
        )
    if crt == "1" and regime is None:
        if valores is not None:
            raise ValueError(
                f"{NT_SN}, rejeição 1100: gIBSCBS não pode ser informado para optante sem regime regular"
            )
        if not (tem_ibs_sn and tem_cbs_sn):
            raise ValueError(
                f"{NT_SN}, rejeição 1101: gTribSN com gIBSSN e gCBSSN é obrigatório para optante sem regime regular"
            )
    regular = (crt in ("1", "2") and regime == "1") or (crt == "3" and regime == "4")
    if regular and simples is not None:
        raise ValueError(
            f"{NT_SN}, rejeição 1102: gTribSN não deve ser informado para contribuinte no regime regular"
        )
    if (crt == "2" and regime is None) or (crt == "3" and regime == "3"):
        regra = "1103" if crt == "2" else "1106"
        if not tem_cbs_sn:
            raise ValueError(f"{NT_SN}, rejeição {regra}: gTribSN deve trazer gCBSSN")
        if tem_ibs_sn:
            raise ValueError(
                f"{NT_SN}, rejeição {'1104' if crt == '2' else '1106'}: gIBSSN não deve ser informado"
            )
    if crt == "3" and regime == "2" and not (valores is not None and tem_ibs_sn and tem_cbs_sn):
        raise ValueError(
            f"{NT_SN}, rejeição 1105: opção pendente pelo Simples exige gIBSCBS e gTribSN com gIBSSN e gCBSSN"
        )


# ---------------------------------------------------------------------------
# XML
# ---------------------------------------------------------------------------


def _parcela_xml(pai: etree._Element, tag: str, prefixo: str, parcela: Parcela) -> None:
    grupo = sub(pai, tag)
    sub(grupo, f"p{prefixo}", percentual_rtc(parcela.aliquota, f"{tag}/p{prefixo}"))
    if parcela.diferimento is not None:
        dif = sub(grupo, "gDif")
        sub(dif, "pDif", percentual_rtc(parcela.diferimento.percentual, f"{tag}/gDif/pDif"))
        sub(dif, "vDif", valor_rtc(parcela.diferimento.valor, f"{tag}/gDif/vDif"))
    if parcela.devolucao is not None:
        dev = sub(grupo, "gDevTrib")
        if parcela.devolucao.percentual is not None:
            sub(dev, "pDevTrib", percentual_rtc(parcela.devolucao.percentual, f"{tag}/pDevTrib"))
        sub(dev, "vDevTrib", valor_rtc(parcela.devolucao.valor, f"{tag}/vDevTrib"))
    if parcela.reducao is not None:
        red = sub(grupo, "gRed")
        sub(red, "pRedAliq", percentual_rtc(parcela.reducao.percentual, f"{tag}/gRed/pRedAliq"))
        sub(
            red,
            "pAliqEfet",
            percentual_rtc(parcela.reducao.aliquota_efetiva, f"{tag}/gRed/pAliqEfet"),
        )
    sub(grupo, f"v{prefixo}", valor_rtc(parcela.valor, f"{tag}/v{prefixo}"))


def xml(imp: etree._Element, ibscbs: IbsCbs) -> None:
    """Cria `IBSCBS` em `imp`, na ordem do `TTribCTe`."""
    grupo = sub(imp, "IBSCBS")
    sub(grupo, "CST", ibscbs.cst)
    sub(grupo, "cClassTrib", ibscbs.c_class_trib)
    if ibscbs.doacao:
        sub(grupo, "indDoacao", "1")
    valores = ibscbs.valores
    if valores is not None:
        g = sub(grupo, "gIBSCBS")
        sub(g, "vBC", valor_rtc(valores.base, "gIBSCBS/vBC"))
        _parcela_xml(g, "gIBSUF", "IBSUF", valores.ibs_uf)
        _parcela_xml(g, "gIBSMun", "IBSMun", valores.ibs_mun)
        sub(g, "vIBS", valor_rtc(valores.valor_ibs, "gIBSCBS/vIBS"))
        _parcela_xml(g, "gCBS", "CBS", valores.cbs)
        regular = valores.tributacao_regular
        if regular is not None:
            reg = sub(g, "gTribRegular")
            sub(reg, "CSTReg", regular.cst)
            sub(reg, "cClassTribReg", regular.c_class_trib)
            for tag, valor, eh_percentual in (
                ("pAliqEfetRegIBSUF", regular.aliquota_ibs_uf, True),
                ("vTribRegIBSUF", regular.valor_ibs_uf, False),
                ("pAliqEfetRegIBSMun", regular.aliquota_ibs_mun, True),
                ("vTribRegIBSMun", regular.valor_ibs_mun, False),
                ("pAliqEfetRegCBS", regular.aliquota_cbs, True),
                ("vTribRegCBS", regular.valor_cbs, False),
            ):
                formatar = percentual_rtc if eh_percentual else valor_rtc
                sub(reg, tag, formatar(valor, f"gTribRegular/{tag}"))
    simples = ibscbs.simples
    if simples is not None:
        sn = sub(grupo, "gTribSN")
        for tag, aliquota_sn, valor_sn, prefixo in (
            ("gIBSSN", simples.aliquota_ibs, simples.valor_ibs, "IBSSN"),
            ("gCBSSN", simples.aliquota_cbs, simples.valor_cbs, "CBSSN"),
        ):
            if aliquota_sn is None or valor_sn is None:
                continue
            par = sub(sn, tag)
            sub(par, f"p{prefixo}", percentual_rtc(aliquota_sn, f"{tag}/p{prefixo}"))
            sub(par, f"v{prefixo}", valor_rtc(valor_sn, f"{tag}/v{prefixo}"))
    if ibscbs.estorno is not None:
        est = sub(grupo, "gEstornoCred")
        sub(est, "vIBSEstCred", valor_rtc(ibscbs.estorno.valor_ibs, "gEstornoCred/vIBSEstCred"))
        sub(est, "vCBSEstCred", valor_rtc(ibscbs.estorno.valor_cbs, "gEstornoCred/vCBSEstCred"))


__all__ = [
    "NT",
    "Devolucao",
    "Diferimento",
    "EstornoCredito",
    "IbsCbs",
    "Parcela",
    "ReducaoAliquota",
    "SimplesNacional",
    "TotaisIbsCbs",
    "TotalParcela",
    "TributacaoRegular",
    "ValoresIbsCbs",
    "percentual_rtc",
    "validar",
    "validar_regime",
    "valor_rtc",
    "xml",
]
