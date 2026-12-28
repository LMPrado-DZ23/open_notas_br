"""IBS e CBS no CT-e (grupo `imp/IBSCBS`, tipo `TTribCTe` do `DFeTiposBasicos_v1.00.xsd`).

Fontes: NT CT-e 2025.001 v1.14b (`sources/oficiais/insumos-2026-12-03/cte/notas-tecnicas/`), §3 (leiaute), §5
(regras do IBS/CBS) e §7 (`vTotDFe`); NT CT-e 2026.004 v1.02 (`sources/oficiais/cte-nt-2026-004-2026-12-14/`), §3
(alíquotas por ano, exceção da homologação); NT CT-e 2027.001 v1.00 (`sources/oficiais/leva-dfe-2026-12-23/`), p. 3
(alíquotas de 01/01 a 28/02/2027) e §6 (`vTotDFe`); alíquotas da LC 214/2025 pelo motor tributário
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

"Alíquota" é a efetiva (`pAliqEfet`) quando há `gRed` (Observação 2 das regras).

**Pelas tabelas oficiais** (`app.rtc`, vigentes na data de emissão), com os rótulos de `ROTULOS`:

| Regra (cStat) | Conferência |
|---|---|
| 002, 003, 004, 004-a (311, 312, 313, 388) | CST e `cClassTrib` existem, são par e cabem no modelo (coluna CT-e ou CT-e OS) |
| 005 (314); NT 2026.005 §6, 01 (315) | `gIBSCBS` vedado ou exigido pelo CST; a exigência não alcança o CRT 1 sem regime regular nem o MEI |
| 009, 017, 024 (366, 369, 383) e 010, 018, 025 (367, 381, 384) | `gRed` exigido e vedado pelo CST |
| 009-a, 017-a, 024-a (389, 391, 393) | `pRedAliq` do `cClassTrib` |
| 011, 019, 026 (319, 324, 328) e 012, 020, 027 (368, 382, 385) | `gDif` exigido e vedado pelo CST |
| 030, 030-a, 031, 032 (330, 322, 331, 332) | tributação regular exigida, vedada e com códigos que existem |
| 052, 053 (303, 304) | estorno de crédito vedado e exigido |
| NT 2026.004 §3 (1056, 1057) | `indDoacao` vedado e exigido |
| NT 2026.004 §3 (316, 321, 326) | alíquota do ano e do ambiente (LC 214/25, arts. 343, 344 e 346; CBS de 2027, 10,4%; as dos dois anos até 28/02/2027); zero na tributação regular |

Na 326, a CBS zero de 2026 também é aceita nas exceções da norma: CRT 2 sem `tpRegimeIBSCBS` (NT 2026.005 §6, 05; desde
01/03/2027 ela é obrigatória, 06) e área incentivada. As duas NT descrevem a área de formas diferentes (a 2025.001 por estado,
a 2026.004 por município) e as duas pedem o emitente dentro dela: a CBS zero só é recusada quando a UF do emitente não
tem área nenhuma (`UFS_COM_AREA_INCENTIVADA`); o resto fica com o autorizador. Desde 01/03/2027 a exceção pede o `gALCZFMCBS`;
como este motor não o monta, a tolerância pela UF continua. A CBS de 2027 é a da Tabela de Alíquotas da CBS, conferida só no
`cClassTrib` de alíquota padrão (`app.rtc.regras`). Ano sem alíquota publicada (CBS de 2028 em diante, IBS de 2029 em diante)
não é conferido. Também ficam com o autorizador a compatibilidade entre o CST e o
`cClassTrib` da tributação regular (a 004 fala só do par do `IBSCBS`) e o `cClassTrib` em que as duas tabelas oficiais
divergem (`app.rtc.tabelas.existe_classificacao`). Compras governamentais (`gCompraGov`, `gTribCompraGov`) e o grupo
`gALCZFMCBS` não são montados por este motor. O CT-e OS (modelo 67) usa o mesmo grupo (`TTribCTe`) e as mesmas regras,
com a coluna dele na tabela de `cClassTrib` (`modelo="cteos"`).

**Do documento** (`conferir_documento`, CT-e e CT-e OS): 1055 (doação), 360 e 365 (`vTotDFe`) e 531 (valor a receber).
A 1055 compara o **CNPJ-Base**: a regra da NT 2026.004 v1.02 §3, p. 9, diz "o CNPJ-Base/CPF do emitente deve ser
diferente do CNPJ-Base/CPF do tomador do serviço" (o texto curto da rejeição omite o "Base").

**Obrigatoriedade.** A regra 001 (rejeição 310, grupo `IBSCBS` não informado) é "Futura" na NT 2025.001 v1.14b §5, sem
data e com exceção para os CRT 1, 2 e 4: o grupo é opcional no pedido. Informado, todas as regras valem.

Simples Nacional: NT CT-e 2026.005 SN v1.02 (`sources/oficiais/leva-dfe-2026-12-23/`), que adiou em produção para
01/03/2027 as regras 1101 e 1103 a 1106 (`app.dfe_servicos.simples`; antes disso a resposta avisa), §4
(regras 1090 a 1092 do `tpRegimeIBSCBS`) e §6 (regras 1100 a 1107: quais grupos, `gIBSCBS` e `gTribSN`, cada combinação
de CRT e regime leva). Os valores de `gIBSSN`/`gCBSSN` são alíquota efetiva e valor do regime: a NT não dá conta
para conferir. As regras 1108 e 1109 são da compra governamental, que este motor não monta.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from lxml import etree

from app.core.catalogo_erros import CodigoErro
from app.cte.comum import TOLERANCIA, sub
from app.dfe_servicos import simples as regras_sn
from app.rtc import regras, tabelas
from app.tributario import incidencia

NT = "NT CT-e 2025.001 v1.14b"
NT_VL = "NT CT-e 2026.004 v1.02"
NT_SN = "NT CT-e 2026.005 SN v1.02"


def _cita(nt: str, regra: str, rejeicao: str) -> str:
    return f"{nt}, {regra}, rejeição {rejeicao}"


#: Regras de CST, `cClassTrib` e alíquota: NT 2025.001 v1.14b §5, NT 2026.004 v1.02 §3 e NT 2026.005 SN v1.02 §6.
ROTULOS = regras.Rotulos(
    regra={
        "cst": _cita(NT, "regra 002", "311"),
        "classificacao": _cita(NT, "regra 003", "312"),
        "classificacao_cst": _cita(NT, "regra 004", "313"),
        "classificacao_modelo": _cita(NT, "regra 004-a", "388"),
        "cst_regular": _cita(NT, "regra 031", "331"),
        "classificacao_regular": _cita(NT, "regra 032", "332"),
        "cst_veda_gibscbs": _cita(NT, "regra 005", "314"),
        "cst_exige_gibscbs": _cita(NT_SN, "§6 regra 01", "315"),
        "reducao_compra_gov.UF": _cita(NT, "regra 009", "366"),
        "reducao_compra_gov.Mun": _cita(NT, "regra 017", "369"),
        "reducao_compra_gov.CBS": _cita(NT, "regra 024", "383"),
        "reducao_do_cclasstrib.UF": _cita(NT, "regra 009-a", "389"),
        "reducao_do_cclasstrib.Mun": _cita(NT, "regra 017-a", "391"),
        "reducao_do_cclasstrib.CBS": _cita(NT, "regra 024-a", "393"),
        "cst_veda_reducao.UF": _cita(NT, "regra 010", "367"),
        "cst_veda_reducao.Mun": _cita(NT, "regra 018", "381"),
        "cst_veda_reducao.CBS": _cita(NT, "regra 025", "384"),
        "cst_exige_diferimento.UF": _cita(NT, "regra 011", "319"),
        "cst_exige_diferimento.Mun": _cita(NT, "regra 019", "324"),
        "cst_exige_diferimento.CBS": _cita(NT, "regra 026", "328"),
        "cst_veda_diferimento.UF": _cita(NT, "regra 012", "368"),
        "cst_veda_diferimento.Mun": _cita(NT, "regra 020", "382"),
        "cst_veda_diferimento.CBS": _cita(NT, "regra 027", "385"),
        "regular_exigido": _cita(NT, "regra 030", "330"),
        "regular_vedado": _cita(NT, "regra 030-a", "322"),
        "estorno_vedado": _cita(NT, "regra 052", "303"),
        "estorno_exigido": _cita(NT, "regra 053", "304"),
        "doacao_vedada": _cita(NT_VL, "§3", "1056"),
        "doacao_exigida": _cita(NT_VL, "§3", "1057"),
        "aliquota.UF": _cita(NT_VL, "§3", "316"),
        "aliquota.Mun": _cita(NT_VL, "§3", "321"),
        "aliquota.CBS": _cita(NT_VL, "§3", "326"),
    },
    reducao_vedada_sem_aliquota=False,
    reducao_compra_gov_so_com_aliquota=False,
    compra_gov_uf=True,
    sem_regra=frozenset({"classificacao_cst_regular"}),
)
#: Estados com município da ZFM ou de ALC nas duas descrições da área incentivada (NT 2025.001 §5, regra 023; NT
#: 2026.004 §3).
UFS_COM_AREA_INCENTIVADA = frozenset({"AC", "AM", "AP", "RO", "RR"})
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
    rejeições 350 a 359, 305 e 306; o 009/356 diz que o `vIBS` é `vIBSUF + vIBSMun`) e a NT CT-e 2026.005 SN v1.02 §7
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


def _ppm(percentual: Decimal) -> int:
    return int(percentual * 10_000)


def _grupo(ibscbs: IbsCbs) -> SimpleNamespace:
    """O `IBSCBS` com os nomes que `app.rtc.regras` lê (`app.rtc.grupos`); os valores não entram nestas regras."""

    def parcela(tag: str, p: Parcela) -> SimpleNamespace:
        return SimpleNamespace(
            **{f"p{tag}_ppm": _ppm(p.aliquota), f"v{tag}_cents": None},
            gDif=p.diferimento,
            gRed=(
                SimpleNamespace(pRedAliq_ppm=_ppm(p.reducao.percentual))
                if p.reducao is not None
                else None
            ),
        )

    valores = ibscbs.valores
    grupo = None
    if valores is not None:
        regular = valores.tributacao_regular
        grupo = SimpleNamespace(
            gIBSUF=parcela("IBSUF", valores.ibs_uf),
            gIBSMun=parcela("IBSMun", valores.ibs_mun),
            gCBS=parcela("CBS", valores.cbs),
            gTribRegular=(
                SimpleNamespace(CSTReg=regular.cst, cClassTribReg=regular.c_class_trib)
                if regular is not None
                else None
            ),
        )
    return SimpleNamespace(
        CST=ibscbs.cst,
        cClassTrib=ibscbs.c_class_trib,
        indDoacao="1" if ibscbs.doacao else None,
        gIBSCBS=grupo,
        gEstornoCred=ibscbs.estorno,
    )


class RecusaPelasTabelas(ValueError):
    """CST, `cClassTrib`, indicadores ou alíquota recusados: `detalhes` traz cada regra com o cStat."""

    def __init__(self, detalhes: list[dict[str, object]]) -> None:
        self.detalhes = detalhes
        super().__init__("; ".join(f"{d['regra']}: {d['campo']}" + _valores(d) for d in detalhes))


def _valores(detalhe: dict[str, object]) -> str:
    partes = [f"{nome} {detalhe[nome]}" for nome in ("recebido", "esperado") if nome in detalhe]
    return f" ({', '.join(partes)})" if partes else ""


def conferir_tabelas(
    ibscbs: IbsCbs,
    *,
    emissao: date,
    homologacao: bool,
    crt: str,
    regime: str | None,
    uf_emitente: str,
    modelo: str = "cte",
) -> None:
    """CST, `cClassTrib`, indicadores e alíquota do ano; `RecusaPelasTabelas` com todas as regras e os cStat.

    `modelo`: coluna da tabela de cClassTrib, "cte" (modelo 57, inclusive o Simplificado) ou "cteos" (67).
    """
    recusas: list[dict[str, object]] = []

    def registrar(_codigo: CodigoErro, *, item: int, grupo: str, **detalhe: object) -> None:
        campo = grupo.replace(".", "/").removesuffix("_ppm")
        recusas.append({"campo": f"IBSCBS/{campo}", **detalhe})

    sem_regime_regular = crt == "2" and regime is None
    regras.conferir_pelas_tabelas(
        registrar,
        1,
        _grupo(ibscbs),
        regras.Contexto(
            emissao=emissao,
            homologacao=homologacao,
            cmun_fg="",
            cmun_emit="",
            isuf_emit=None,
            cnpj_emit="",
            cnpj_dest=None,
            modelo=modelo,
        ),
        ROTULOS,
        exige_gibscbs=crt == regras_sn.CRT_REGIME_NORMAL
        or regras_sn.exige_gibscbs(crt, regime, emissao, homologacao=homologacao),
        # NT 2026.005 §6, 06, exceção 3: a mesma alíquota zero obrigatória desde a incidência que o `gALCZFMCBS` dá.
        alczfm=sem_regime_regular,
        cbs_zero=sem_regime_regular or uf_emitente in UFS_COM_AREA_INCENTIVADA,
    )
    if recusas:
        raise RecusaPelasTabelas(recusas)


def validar(
    ibscbs: IbsCbs,
    *,
    emissao: date,
    homologacao: bool,
    crt: str,
    regime: str | None,
    uf_emitente: str,
    modelo: str = "cte",
) -> None:
    """Confere as contas do grupo e depois as tabelas; levanta `ValueError` com a regra e o cStat da NT."""
    if ibscbs.valores is not None:
        _conferir_contas(ibscbs.valores)
    conferir_tabelas(
        ibscbs,
        emissao=emissao,
        homologacao=homologacao,
        crt=crt,
        regime=regime,
        uf_emitente=uf_emitente,
        modelo=modelo,
    )


def _conferir_contas(valores: ValoresIbsCbs) -> None:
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


def conferir_doacao(ibscbs: IbsCbs, *, emitente: str, tomador: str | None) -> None:
    """Rejeição 1055: doação a tomador com o CNPJ-Base do emitente (NT 2026.004 v1.02 §3, p. 9).

    `emitente` é CNPJ. CPF de tomador nunca é recusado, mesmo que comece com os dígitos da raiz.
    """
    if (
        ibscbs.doacao
        and tomador is not None
        and len(tomador) == len(emitente)
        and tomador[:8] == emitente[:8]
    ):
        raise ValueError(
            f"{NT_VL}, §3, rejeição 1055: doação (indDoacao) a tomador com o mesmo CNPJ-Base do emitente"
        )


def conferir_documento(
    ibscbs: IbsCbs | None,
    *,
    emissao: date,
    homologacao: bool,
    crt: str,
    regime: str | None,
    uf_emitente: str,
    cnpj_emitente: str,
    tomador: str | None,
    valor_total: Decimal,
    valor_total_dfe: Decimal | None,
    valor_receber: Decimal,
    modelo: str = "cte",
) -> None:
    """IBS/CBS, `vTotDFe` e valor a receber do documento com um só grupo `IBSCBS` (CT-e 57 e CT-e OS 67)."""
    validar_regime(ibscbs, crt=crt, regime=regime, emissao=emissao, homologacao=homologacao)
    if ibscbs is not None:
        validar(
            ibscbs,
            emissao=emissao,
            homologacao=homologacao,
            crt=crt,
            regime=regime,
            uf_emitente=uf_emitente,
            modelo=modelo,
        )
        conferir_doacao(ibscbs, emitente=cnpj_emitente, tomador=tomador)
        if valor_total_dfe is None:
            raise ValueError(
                f"{NT}, rejeição 360: vTotDFe (valor_total_dfe) é obrigatório com o grupo IBSCBS"
            )
    if valor_total_dfe is not None:
        # NT 2027.001 v1.00 §6, p. 7: até 28/02/2027 o total do DF-e é o vTPrest; de 01/03/2027 em diante soma IBS e CBS.
        esperado = valor_total
        if ibscbs is not None and incidencia.ha_incidencia(emissao):
            esperado += ibscbs.valor_ibs + ibscbs.valor_cbs
        if valor_total_dfe != esperado:
            raise ValueError(
                f"rejeição 365: vTotDFe ({valor_total_dfe}) difere de vTPrest + IBS + CBS ({esperado})"
            )
    teto = valor_total_dfe if valor_total_dfe is not None else valor_total
    if valor_receber > teto:
        raise ValueError(
            "rejeição 531: valor a receber deve ser menor ou igual ao valor da prestação (ou ao vTotDFe)"
        )


def _cst_exige_gibscbs(ibscbs: IbsCbs | None, emissao: date) -> bool:
    """O CST pede o `gIBSCBS` (coluna `IndExigeTrib`). CST fora da tabela é recusado por `validar`."""
    achado = None if ibscbs is None else tabelas.cst(ibscbs.cst, emissao)
    return achado is None or achado.exige_gibscbs


def validar_regime(
    ibscbs: IbsCbs | None, *, crt: str, regime: str | None, emissao: date, homologacao: bool
) -> None:
    """`tpRegimeIBSCBS` x CRT (§4) e os grupos que cada caso leva (§6), quando o grupo IBSCBS é informado.

    As regras 1101 e 1103 a 1106 só valem em produção desde 01/03/2027 (v1.02, pp. 6 a 8); antes disso o grupo vai como veio.
    Na opção pendente pelo CRT 1 o `gIBSCBS` só falta quando o CST o pede (§6, regra 01); nos outros, a 314 o veda.
    """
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
    if crt == "1" and regime is None and valores is not None:
        raise ValueError(
            f"{NT_SN}, rejeição 1100: gIBSCBS não pode ser informado para optante sem regime regular"
        )
    regular = (crt in ("1", "2") and regime == "1") or (crt == "3" and regime == "4")
    if regular and simples is not None:
        raise ValueError(
            f"{NT_SN}, rejeição 1102: gTribSN não deve ser informado para contribuinte no regime regular"
        )
    if not regras_sn.vigente("1101", emissao, homologacao=homologacao):
        return
    if crt == "1" and regime is None and not (tem_ibs_sn and tem_cbs_sn):
        raise ValueError(
            f"{NT_SN}, rejeição 1101: gTribSN com gIBSSN e gCBSSN é obrigatório para optante sem regime regular"
        )
    if (crt == "2" and regime is None) or (crt == "3" and regime == "3"):
        regra = "1103" if crt == "2" else "1106"
        if not tem_cbs_sn:
            raise ValueError(f"{NT_SN}, rejeição {regra}: gTribSN deve trazer gCBSSN")
        if tem_ibs_sn:
            raise ValueError(
                f"{NT_SN}, rejeição {'1104' if crt == '2' else '1106'}: gIBSSN não deve ser informado"
            )
    falta_valores = valores is None and _cst_exige_gibscbs(ibscbs, emissao)
    if crt == "3" and regime == "2" and (falta_valores or not (tem_ibs_sn and tem_cbs_sn)):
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
    "ROTULOS",
    "Devolucao",
    "Diferimento",
    "EstornoCredito",
    "IbsCbs",
    "Parcela",
    "RecusaPelasTabelas",
    "ReducaoAliquota",
    "SimplesNacional",
    "TotaisIbsCbs",
    "TotalParcela",
    "TributacaoRegular",
    "ValoresIbsCbs",
    "conferir_doacao",
    "conferir_documento",
    "conferir_tabelas",
    "percentual_rtc",
    "validar",
    "validar_regime",
    "valor_rtc",
    "xml",
]
