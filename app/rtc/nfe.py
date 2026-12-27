"""Classificação do IBS/CBS do item da NF-e (55) e da NFC-e (65) pelas tabelas oficiais.

Norma: NT 2025.002-RTC v1.62, seção 7 (`sources/oficiais/nfe-rtc-v161-2026-12-14/`); as regras daqui já estavam na
v1.53 (`sources/oficiais/insumos-2026-12-03/nfe/notas-tecnicas/`), com a implantação em produção até 14/12/2026. Só o
que sai da tabela (`app.rtc.tabelas`) e do calendário, e a conta de cada tributo com a tolerância de R$ 0,01 da NT (notas de 2027
em diante, `app.nfe.vigencias`). As regras por etapa estão no contrato v2 (`app.contrato_v2.regras_rtc`) e as do Simples
em `app.rtc.simples_nfe`.

| Assunto | Regra (rejeição) |
|---|---|
| CST e cClassTrib existem, são par e cabem no modelo | UB13-10 (1020), UB14-10 (1023), UB14-20 (1024), UB14-25 (1025) |
| cClassTrib de nota de débito ou de crédito | UB14-60 (1202) |
| `gIBSCBS` vedado e exigido pelo CST | UB13-20 (1021), UB13-30 (1022) |
| diferimento | UB22-10/20 (1029, 1030), UB40-10/20 (1044, 1083), UB59-10/20 (1061, 1090) |
| redução de alíquota | UB26-10/20 (1032, 1033), UB27-10 (1034), UB45-10/20 (1007, 1074), UB46-10 (1046), UB64-10/20 (1028, 1079), UB65-10 (1063) |
| alíquota do ano e do ambiente | UB18-10 (1026), UB37-10 (1036), UB56-10/20 (1037) |
| valor do IBS e da CBS (desde 2027) | UB35-10 (1041), UB54-10 (1052), UB54a-10 (1150), UB67-10 (1069) |
| tributação regular | UB68-10/11 (1065, 1114), UB69-10 (1066), UB70-10 (1067) |
| compra governamental | UB18-20 (1313) e UB37-20 (1314) desde a etapa 3, UB56-20 (1037, exceção 6), UB28-10 (1035), UB47-10 (1047), UB66-10 (1064), UB82a-10/20/30 (1141, 1142, 1144); o cabeçalho em `app.nfe.compra_gov` |
| CBS zero em ZFM/ALC (`gALCZFMCBS`) | UB66a-10/20 (1190, 1191), UB66c-10 (1192), UB66e-10 (1218) |
| inscrição do emitente na SUFRAMA (`ISUFEmit`) | C22-10/20 (1185, 1186); DV do MOC 7.0, Anexo XI.01 |
| monofásico | UB13-39 (1151) e `MONOFASICO` (UB85a-10 a UB104-20) |
| transferência de crédito | UB13-44/45 (1131, 1132) |
| ajuste de competência | UB112-10/20 (1169, 1170) |
| estorno de crédito | UB116-10/20 (1172, 1173) |
| crédito presumido | UB120-10/20 (1049, 1175), UB122-10/12 (1055, 1368), UB122a-10/20 (1324, 1325), UB123-10/20 (1053, 1054), UB127-10/20 (1050, 1058) |
| crédito presumido da ZFM | UB131-10/20/30 (1138, 1134, 1135) |

Fica com o autorizador, por falta de fonte ou de dado:

- UB13-40 (1116, `gIBSCBSMono` exigido pelo CST): "Implementação futura" nos dois ambientes;
- UB13-30: conferida no CRT 3 e no CRT 1 ou 2 com `tpRegimeIBSCBS`. CRT 1 sem ele é exceção da norma, o CRT 4 não informa
  o grupo (`app.rtc.simples_nfe`) e o CRT 2 sem ele fica com o autorizador;
- CBS em homologação em 2026 (UB56-10, exceção 6 aceita também a alíquota de 2027) e a CBS de 2028 em diante: não há
  resolução do Senado publicada. A de 2027 é 10,4% (`app.tributario.reforma.cbs_fixada_por_ato`);
- UB56-10/20 com CRT 2 sem `tpRegimeIBSCBS` (exceção 4) e, em 2026, na NFC-e de emitente em ZFM/ALC sem destinatário
  identificado (a condição 02 da exceção 3 da UB56-10 compara os dois municípios);
- UB54a-10 com `gCredPresOper`: a dedução do crédito presumido depende do `indDeduzCredPres`, que a tabela versionada não
  tem;
- `indDoacao`: a NT da NF-e não tem regra que o compare com o `tpDoacao` do cClassTrib (a 1056 e a 1057 são do CT-e e
  dos documentos da SVRS); a compatibilidade entre `CSTReg` e `cClassTribReg` também não é regra da NT;
- alíquota efetiva (UB28-10, UB47-10, UB66-10) fora da compra governamental;
- `gMonoDif` ("com diferimento" na tabela) não existe no leiaute da v1.61.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any

from app.contrato_v2.regras_rtc import ETAPA_2, ETAPA_3, Etapa
from app.core.catalogo_erros import CodigoErro
from app.nfe.base import digito_verificador
from app.nfe.vigencias import CONTA_DO_IBS_E_DA_CBS, VIRADA, em_teste
from app.rtc import regras, tabelas
from app.tributario.reforma import aliquota_cbs, aliquota_ibs, cbs_fixada_por_ato, ibs_por_ente

NT = "NT 2025.002-RTC v1.62"
#: Coluna da tabela de cClassTrib de cada modelo (`indNFe` e `indNFCe`).
DOCUMENTO = {"55": "nfe", "65": "nfce"}


def _cita(regra: str, rejeicao: str) -> str:
    return f"{NT}, {regra} (rejeição {rejeicao})"


ROTULOS = regras.Rotulos(
    regra={
        "cst": _cita("UB13-10", "1020"),
        "cst_regular": _cita("UB69-10", "1066"),
        "classificacao": _cita("UB14-10", "1023"),
        "classificacao_regular": _cita("UB70-10", "1067"),
        "classificacao_cst": _cita("UB14-20", "1024"),
        "classificacao_modelo": _cita("UB14-25", "1025"),
        "cst_veda_gibscbs": _cita("UB13-20", "1021"),
        "cst_exige_gibscbs": _cita("UB13-30", "1022"),
        "cst_veda_diferimento.UF": _cita("UB22-10", "1029"),
        "cst_exige_diferimento.UF": _cita("UB22-20", "1030"),
        "cst_exige_diferimento.Mun": _cita("UB40-10", "1044"),
        "cst_veda_diferimento.Mun": _cita("UB40-20", "1083"),
        "cst_exige_diferimento.CBS": _cita("UB59-10", "1061"),
        "cst_veda_diferimento.CBS": _cita("UB59-20", "1090"),
        "cst_veda_reducao.UF": _cita("UB26-10", "1032"),
        "cst_veda_reducao.Mun": _cita("UB45-10", "1007"),
        "cst_veda_reducao.CBS": _cita("UB64-10", "1028"),
        "reducao_compra_gov.UF": _cita("UB26-20", "1033"),
        "reducao_compra_gov.Mun": _cita("UB45-20", "1074"),
        "reducao_compra_gov.CBS": _cita("UB64-20", "1079"),
        "reducao_do_cclasstrib.UF": _cita("UB27-10", "1034"),
        "reducao_do_cclasstrib.Mun": _cita("UB46-10", "1046"),
        "reducao_do_cclasstrib.CBS": _cita("UB65-10", "1063"),
        "aliquota.UF": _cita("UB18-10", "1026"),
        "aliquota.Mun": _cita("UB37-10", "1036"),
        "aliquota.CBS": _cita("UB56-10/UB56-20", "1037"),
        "regular_exigido": _cita("UB68-10", "1065"),
        "regular_vedado": _cita("UB68-11", "1114"),
        "estorno_vedado": _cita("UB116-10", "1172"),
        "estorno_exigido": _cita("UB116-20", "1173"),
    },
    reducao_vedada_sem_aliquota=False,
    reducao_compra_gov_so_com_aliquota=False,
    compra_gov_uf=True,
    sem_regra=frozenset({"doacao", "classificacao_cst_regular", "compra_gov_zero"}),
)
#: A UB116-20 (estorno exigido) é só do modelo 55.
ROTULOS_NFCE = regras.Rotulos(
    regra=ROTULOS.regra,
    reducao_vedada_sem_aliquota=False,
    reducao_compra_gov_so_com_aliquota=False,
    compra_gov_uf=True,
    sem_regra=ROTULOS.sem_regra | {"estorno_exigido"},
)

#: Compra da União, de Estado, do Distrito Federal ou de Município em 2027 e 2028: a alíquota do IBS tem regra própria.
ROTULOS_COMPRA_GOV = replace(
    ROTULOS,
    regra={
        **ROTULOS.regra,
        "aliquota.UF": _cita("UB18-20", "1313"),
        "aliquota.Mun": _cita("UB37-20", "1314"),
    },
)

#: UB14-60 (1202): cClassTrib que só existe com um `tpNFDebito` ou `tpNFCredito`. O motor não emite nota de débito nem
#: de crédito (finNFe 5 e 6: 409), então nenhum deles é aceito.
SO_DEBITO_OU_CREDITO = frozenset(
    {"410030", "800001", "800002", "810001", "811001", "811002", "811003"}
)


#: Regra do valor de cada parcela, com tolerância de R$ 0,01.
CONTA_DO_ENTE = {
    "UF": ("UB35-10", "1041"),
    "Mun": ("UB54-10", "1052"),
    "CBS": ("UB67-10", "1069"),
}
#: Regra da alíquota efetiva de cada parcela.
EFETIVA_DO_ENTE = {
    "UF": ("UB28-10", "1035"),
    "Mun": ("UB47-10", "1047"),
    "CBS": ("UB66-10", "1064"),
}
#: UB82a-20: a soma das três parcelas aceita R$ 0,04.
TOLERANCIA_COMPRA_GOV_CENTS = 4

#: UB120-20, exceção 2.
CREDITOS_DE_AREA_INCENTIVADA = frozenset({"07", "10", "11", "13"})


@dataclass(frozen=True, slots=True)
class GrupoMonofasico:
    """`gIBSMonoAdRem`, `gIBSMonoAdValorem`, `gCBSMonoAdRem` ou `gCBSMonoAdValorem`: o período em que vale e as regras
    (número, rejeição) do grupo e dos subgrupos."""

    ate: int | None
    depois_de: int | None
    vedado: tuple[str, str]
    exigido: tuple[str, str]
    #: subgrupo -> (regra que o exige, regra que o veda).
    subgrupos: Mapping[str, tuple[tuple[str, str], tuple[str, str]]]

    def vale_em(self, ano: int) -> bool:
        return (self.ate is None or ano <= self.ate) and (
            self.depois_de is None or ano > self.depois_de
        )


#: Tabela "Ano | IBS | CBS" das regras UB85a-10, UB90-10, UB95a-10 e UB100-10: IBS ad valorem até 2028 e ad rem desde
#: 2029; CBS ad valorem em 2026 e ad rem desde 2027.
MONOFASICO: dict[str, GrupoMonofasico] = {
    "gIBSMonoAdRem": GrupoMonofasico(
        ate=None,
        depois_de=2028,
        vedado=("UB85a-10", "1219"),
        exigido=("UB85a-20", "1220"),
        subgrupos={
            "gMonoPadrao": (("UB86-10", "1125"), ("UB86-20", "1126")),
            "gMonoReten": (("UB87-10", "1127"), ("UB87-20", "1128")),
            "gMonoRet": (("UB88-10", "1108"), ("UB88-20", "1109")),
            "gpBioDiferenca": (("UB89-10", "1224"), ("UB89-20", "1225")),
        },
    ),
    "gIBSMonoAdValorem": GrupoMonofasico(
        ate=2028,
        depois_de=None,
        vedado=("UB90-10", "1228"),
        exigido=("UB90-20", "1229"),
        subgrupos={
            "gMonoPadrao": (("UB91-10", "1230"), ("UB91-20", "1231")),
            "gMonoReten": (("UB92-10", "1235"), ("UB92-20", "1236")),
            "gMonoRet": (("UB93-10", "1238"), ("UB93-20", "1239")),
            "gpBioDiferenca": (("UB94-10", "1241"), ("UB94-20", "1242")),
        },
    ),
    "gCBSMonoAdRem": GrupoMonofasico(
        ate=None,
        depois_de=2026,
        vedado=("UB95a-10", "1245"),
        exigido=("UB95a-20", "1246"),
        subgrupos={
            "gMonoPadrao": (("UB96-10", "1247"), ("UB96-20", "1248")),
            "gMonoReten": (("UB97-10", "1250"), ("UB97-20", "1251")),
            "gMonoRet": (("UB98-10", "1253"), ("UB98-20", "1254")),
            "gpBioDiferenca": (("UB99-10", "1148"), ("UB99-20", "1149")),
        },
    ),
    "gCBSMonoAdValorem": GrupoMonofasico(
        ate=2026,
        depois_de=None,
        vedado=("UB100-10", "1258"),
        exigido=("UB100-20", "1259"),
        subgrupos={
            "gMonoPadrao": (("UB101-10", "1260"), ("UB101-20", "1261")),
            "gMonoReten": (("UB102-10", "1263"), ("UB102-20", "1264")),
            "gMonoRet": (("UB103-10", "1266"), ("UB103-20", "1267")),
            "gpBioDiferenca": (("UB104-10", "1269"), ("UB104-20", "1270")),
        },
    ),
}


@dataclass(frozen=True, slots=True)
class ContextoNfe:
    modelo: str
    crt: str
    fin_nfe: str
    #: data da emissão (`dhEmi`) no fuso do documento.
    emissao: date
    homologacao: bool
    cmun_emit: str
    #: `None`: NFC-e sem destinatário identificado.
    cmun_dest: str | None
    #: `ISUFEmit`.
    isuf_emit: str | None = None
    #: `NFref/refNFe` e `refNFeSig`.
    chaves_referenciadas: tuple[str, ...] = ()
    #: `tpRegimeIBSCBS` (C21a, NT 2026.005 v1.01).
    tp_regime: str | None = None
    #: `ide/gCompraGov`.
    compra_gov: regras.CompraGov | None = None

    @property
    def ente_na_transicao(self) -> str | None:
        """`tpEnteGov` 1 a 4 em 2027 e 2028, quando a compra governamental muda a alíquota de cada ente."""
        if self.compra_gov is None or self.emissao.year not in (2027, 2028):
            return None
        ente = self.compra_gov.tpEnteGov
        return ente if ente in regras.ENTES_GOVERNAMENTAIS else None

    @property
    def exige_gibscbs(self) -> bool:
        """UB13-30 (1022): fora da devolução (exceção 1), o regime normal e o Simples que optou pelo regime regular."""
        regular = self.crt == "3" or (self.crt in {"1", "2"} and self.tp_regime is not None)
        return regular and self.fin_nfe != "4"

    @property
    def de_nota_anterior_a_2027(self) -> bool:
        """Exceção 1 da UB95a-20 e da UB100-10 (NT 2025.002-RTC v1.62): complementar ou devolução com NF-e ou NFC-e
        referenciada no cabeçalho emitida antes de 2027. O ano é o `AAMM` da chave (posições 3 e 4)."""
        return self.fin_nfe in {"2", "4"} and any(
            chave[2:4] < "27" for chave in self.chaves_referenciadas
        )


def conferir_suframa_do_emitente(
    registrar: regras.Registrar, isuf: str | None, cmun_emit: str
) -> None:
    """C22-10 (1185) e C22-20 (1186). DV: módulo 11 com pesos 2 a 9, zero para resto 0 ou 1, o mesmo da chave de
    acesso; o setor (dois primeiros dos nove dígitos) não pode ser "00" (MOC 7.0, Anexo XI.01, p. 236)."""
    if isuf is None:
        return
    tag = "emit/ISUFEmit"
    if cmun_emit not in regras.AREA_INCENTIVADA:
        registrar(
            CodigoErro.REGRA_LEIAUTE,
            tag=tag,
            regra=_cita("C22-10", "1185"),
            esperado="emitente em município da ZFM ou de ALC",
            recebido=cmun_emit,
        )
    if isuf.zfill(9).startswith("00") or digito_verificador(isuf[:-1]) != isuf[-1]:
        registrar(
            CodigoErro.REGRA_LEIAUTE,
            tag=tag,
            regra=_cita("C22-20", "1186"),
            esperado="inscrição com dígito verificador válido (MOC 7.0, Anexo XI.01)",
            recebido=isuf,
        )


def ncm_permite_cbs_zero(ncm: str) -> bool:
    """Condição 01 da exceção 3 da UB56-10 (NT 2025.002-RTC v1.62, p. 59), a mesma lista da UB66a-20.

    A CBS zero é permitida quando o NCM **não** inicia por: "a) 93 (armas e munições); b) 24 (fumos e derivados); c) 2203 a
    2208 (bebidas alcoólicas); d) 8703 (automóveis de passageiros); e) 33, exceto 3303 a 3307 (produtos de perfumaria ou
    de toucador)". Na letra e, a exceção devolve a permissão: 3303 a 3307 **são permitidos**, e o resto do capítulo 33
    (3301 e 3302) não é.
    """
    if ncm.startswith("33"):
        return "3303" <= ncm[:4] <= "3307"
    return not (ncm.startswith(("93", "24", "8703")) or "2203" <= ncm[:4] <= "2208")


def _ppm(percentual: Decimal) -> int:
    return int(percentual * 10_000)


def _aliquotas_de_teste(emissao: date) -> dict[str, frozenset[int]]:
    """Alíquotas de 2026 e de 2027 aceitas enquanto o destaque é de teste (`em_teste`).

    A exceção do IBS (UB18-10 e UB37-10) não tem data inicial e alcança também a nota de 2026. A da CBS (UB56-20) só começa
    em 2027, por isso aqui entra apenas a de 2026, que naquele ano já é a única."""
    if not em_teste(emissao):
        return {}
    anos = [ibs_por_ente(ano) for ano in (2026, 2027)]
    return {
        "UF": frozenset(_ppm(partes["estadual"]) for partes in anos),
        "Mun": frozenset(_ppm(partes["municipal"]) for partes in anos),
        "CBS": frozenset({_ppm(aliquota_cbs(2026).valor)}),
    }


def _entes_fora(ctx: ContextoNfe) -> frozenset[str]:
    """Entes que as exceções da UB18-10, da UB37-10 e da UB56-10/20 dispensam (e os que a fonte não resolve)."""
    fora: set[str] = set()
    ano = ctx.emissao.year
    if ctx.fin_nfe in {"2", "4"}:
        # Exceção 2 da UB18-10, da UB37-10 e da UB56-20; a UB56-10 (CBS de 2026) não a tem.
        fora |= {"UF", "Mun"} | ({"CBS"} if ano >= 2027 else set())
    if (ctx.crt == "2" and ctx.tp_regime is None) or (ano == 2026 and ctx.homologacao):
        fora.add("CBS")
    if ano < 2027 and ctx.cmun_dest is None and ctx.cmun_emit in regras.AREA_INCENTIVADA:
        fora.add("CBS")
    if ctx.compra_gov is not None and ctx.compra_gov.tpEnteGov in regras.ENTES_GOVERNAMENTAIS:
        # A UB18-10 e a UB37-10 excluem esta compra (o trecho "ano da emissão menor que 2027 ou" está riscado na v1.62, p. 53
        # e 56); a UB18-20 e a UB37-20 começam na etapa 3 e vão até 2028.
        ambiente = "homologacao" if ctx.homologacao else "producao"
        if ano > 2028 or not ETAPA_3.vigente(ctx.emissao, ambiente):
            fora |= {"UF", "Mun"}
    return frozenset(fora)


class _Conferencia:
    """As regras de um item, com a tag no formato do contrato v2 (`IBSCBS/gIBSCBS/gIBSUF/gRed`)."""

    def __init__(
        self,
        registrar: regras.Registrar,
        item: int,
        ibscbs: Any,
        ctx: ContextoNfe,
        *,
        ncm: str,
        bem_usado: str | None,
    ) -> None:
        self._registrar = registrar
        self._item = item
        self._ibscbs = ibscbs
        self._ctx = ctx
        self._ncm = ncm
        self._bem_usado = bem_usado
        self._cst = tabelas.cst(ibscbs.CST, ctx.emissao)
        self._classe = tabelas.classificacao(ibscbs.cClassTrib, ctx.emissao)

    def _das_comuns(
        self, codigo: CodigoErro, *, item: int, grupo: str, regra: str, **detalhe: object
    ) -> None:
        raiz = grupo.split(".", 1)[0]
        filhos = {"gIBSUF", "gIBSMun", "gCBS", "gTribRegular"}
        tag = "/".join(("gIBSCBS", grupo) if raiz in filhos else (grupo,)).replace(".", "/")
        self._registrar(
            codigo,
            item=item,
            tag=f"IBSCBS/{tag.removesuffix('_ppm')}",
            regra=regra,
            **{"esperado": "conforme a tabela", "recebido": None, **detalhe},
        )

    def _regra(
        self,
        tag: str,
        regra: tuple[str, str],
        *,
        esperado: object,
        recebido: object,
        codigo: CodigoErro = CodigoErro.REGRA_LEIAUTE,
    ) -> None:
        self._registrar(
            codigo,
            item=self._item,
            tag=f"IBSCBS/{tag}",
            regra=_cita(*regra),
            esperado=esperado,
            recebido=recebido,
        )

    def _vedado(self, tag: str, regra: tuple[str, str]) -> None:
        self._regra(tag, regra, esperado="ausente", recebido="informado")

    def _exigido(self, tag: str, regra: tuple[str, str]) -> None:
        self._regra(tag, regra, esperado="informado", recebido=None)

    def _indicador(
        self,
        tag: str,
        *,
        ligado: bool,
        veda: tuple[str, str],
        exige: tuple[str, str] | None,
    ) -> None:
        """Grupo informado com o indicador 0, ou ausente com o indicador 1 (`exige` só onde a NT tem a regra)."""
        informado = getattr(self._ibscbs, tag, None) is not None
        if informado and not ligado:
            self._vedado(tag, veda)
        if exige is not None and ligado and not informado:
            self._exigido(tag, exige)

    def conferir(self) -> None:
        self._comuns()
        nfe = self._ctx.modelo == "55"
        if nfe and self._ibscbs.cClassTrib in SO_DEBITO_OU_CREDITO:
            self._regra(
                "cClassTrib",
                ("UB14-60", "1202"),
                esperado="cClassTrib de NF-e que não é nota de débito nem de crédito",
                recebido=self._ibscbs.cClassTrib,
            )
        g = self._ibscbs.gIBSCBS
        compra = self._ctx.compra_gov
        if nfe and g is not None and compra is None and g.gTribCompraGov is not None:
            self._vedado("gIBSCBS/gTribCompraGov", ("UB82a-30", "1144"))
        if g is not None and compra is not None:
            self._compra_gov(g, compra)
        if g is not None and (
            compra is not None or CONTA_DO_IBS_E_DA_CBS.vale_em(self._ctx.emissao)
        ):
            self._contas(g)
        if g is not None and g.gCBS.gALCZFMCBS is not None:
            self._area_incentivada(g.vBC_cents, g.gCBS.gALCZFMCBS)
        if self._cst is not None:
            self._pelo_cst(self._cst, nfe=nfe)
        if self._classe is not None:
            self._monofasico(self._classe)
        self._credito_presumido(nfe=nfe)

    def _comuns(self) -> None:
        ctx, ibscbs = self._ctx, self._ibscbs
        g = ibscbs.gIBSCBS
        cbs = g.gCBS if g is not None else None
        do_ato = cbs_fixada_por_ato(ctx.emissao)
        cbs_do_ano = do_ato.valor if do_ato is not None else None
        if cbs_do_ano is not None and ctx.ente_na_transicao == "1" and not em_teste(ctx.emissao):
            # UB56-20, exceção 6: na compra da União, a CBS é a soma das alíquotas de IBSUF, IBSMun e CBS vigentes.
            cbs_do_ano += aliquota_ibs(ctx.emissao).valor
        rotulos = ROTULOS if ctx.modelo == "55" else ROTULOS_NFCE
        contexto = regras.Contexto(
            emissao=ctx.emissao,
            homologacao=ctx.homologacao,
            cmun_fg=ctx.cmun_dest or "",
            cmun_emit=ctx.cmun_emit,
            isuf_emit=ctx.isuf_emit,
            cnpj_emit="",
            cnpj_dest=None,
            compra_gov=ctx.compra_gov,
            modelo=DOCUMENTO[ctx.modelo],
            cbs_do_ato_ppm=_ppm(cbs_do_ano) if cbs_do_ano is not None else None,
            tambem_aceitas=_aliquotas_de_teste(ctx.emissao),
        )
        regras.conferir_pelas_tabelas(
            self._das_comuns,
            self._item,
            ibscbs,
            contexto,
            ROTULOS_COMPRA_GOV if ctx.ente_na_transicao is not None else rotulos,
            exige_gibscbs=ctx.exige_gibscbs,
            alczfm=cbs is not None and cbs.gALCZFMCBS is not None,
            # UB56-10: exceção 5 (indTransicao408) ou exceção 3 (NCM e os dois municípios na mesma ZFM/ALC). A UB56-20, de
            # 2027 em diante, só tem a do indTransicao408: na área incentivada, a CBS zero pede o gALCZFMCBS.
            cbs_zero=(cbs is not None and cbs.indTransicao408 is not None)
            or (
                ctx.emissao < VIRADA
                and ncm_permite_cbs_zero(self._ncm)
                and regras.mesma_area_incentivada(contexto.cmun_fg, ctx.cmun_emit)
            ),
            fora=_entes_fora(ctx),
        )

    def _compra_gov(self, g: Any, compra: regras.CompraGov) -> None:
        """Alíquota efetiva com o redutor e o `gTribCompraGov`."""
        for ente, grupo, aliquota, _valor in regras.parcelas(g):
            nome = "gCBS" if ente == "CBS" else f"gIBS{ente}"
            if grupo.gRed is None:
                continue
            efetiva = regras.aliquota_efetiva(
                aliquota, reducao=grupo.gRed.pRedAliq_ppm, redutor=compra.pRedutor_ppm
            )
            # Quatro casas "com arredondamento na última": meio ponto da última casa é o empate, aceito dos dois lados.
            if abs(grupo.gRed.pAliqEfet_ppm - efetiva) > Decimal("0.5"):
                self._regra(
                    f"gIBSCBS/{nome}/gRed/pAliqEfet",
                    EFETIVA_DO_ENTE[ente],
                    esperado=round(efetiva),
                    recebido=grupo.gRed.pAliqEfet_ppm,
                    codigo=CodigoErro.TRIBUTO_INCONSISTENTE,
                )
        composicao = g.gTribCompraGov
        if composicao is None:
            # UB82a-10: "se informado grupo gIBSCBS". O CST que não admite o gIBSCBS já é recusado pela UB13-20.
            if self._cst is None or self._cst.exige_gibscbs:
                self._exigido("gIBSCBS/gTribCompraGov", ("UB82a-10", "1141"))
            return
        informado = composicao.vTribIBSUF_cents + composicao.vTribIBSMun_cents
        informado += composicao.vTribCBS_cents
        devido = g.gIBSUF.vIBSUF_cents + g.gIBSMun.vIBSMun_cents + g.gCBS.vCBS_cents
        if abs(informado - devido) > TOLERANCIA_COMPRA_GOV_CENTS:
            self._regra(
                "gIBSCBS/gTribCompraGov",
                ("UB82a-20", "1142"),
                esperado=devido,
                recebido=informado,
                codigo=CodigoErro.TRIBUTO_INCONSISTENTE,
            )

    def _contas(self, g: Any) -> None:
        """Valor de cada tributo = (vBC - vRedBC) x alíquota (a efetiva, com `gRed`) - vDif - vDevTrib, com R$ 0,01 de
        tolerância (observação 1 de cada regra). A soma `vIBS` é exata."""
        reducao = getattr(g, "gRedBC", None)
        for ente, grupo, aliquota, valor in regras.parcelas(g):
            tributo = "CBS" if ente == "CBS" else "IBS"
            menos = getattr(reducao, f"vRedBC{tributo}_cents", None) or 0
            efetiva = grupo.gRed.pAliqEfet_ppm if grupo.gRed is not None else aliquota
            devido = regras.valor_da_conta(g.vBC_cents - menos, efetiva)
            devido -= grupo.gDif.vDif_cents if grupo.gDif is not None else 0
            devido -= grupo.gDevTrib.vDevTrib_cents if grupo.gDevTrib is not None else 0
            if abs(valor - devido) > 1:
                nome = "gCBS" if ente == "CBS" else f"gIBS{ente}"
                self._regra(
                    f"gIBSCBS/{nome}/v{nome[1:]}",
                    CONTA_DO_ENTE[ente],
                    esperado=devido,
                    recebido=valor,
                    codigo=CodigoErro.TRIBUTO_INCONSISTENTE,
                )
        soma = g.gIBSUF.vIBSUF_cents + g.gIBSMun.vIBSMun_cents
        if g.vIBS_cents != soma and self._ibscbs.gCredPresOper is None:
            self._regra(
                "gIBSCBS/vIBS",
                ("UB54a-10", "1150"),
                esperado=soma,
                recebido=g.vIBS_cents,
                codigo=CodigoErro.TRIBUTO_INCONSISTENTE,
            )

    def _area_incentivada(self, base_cents: int, alc: Any) -> None:
        ctx = self._ctx
        tag = "gIBSCBS/gCBS/gALCZFMCBS"
        if ctx.isuf_emit is None:
            self._regra(
                tag,
                ("UB66a-10", "1190"),
                esperado="emitente com inscrição na SUFRAMA (ISUFEmit)",
                recebido=None,
            )
        # Sem destinatário identificado (NFC-e), só se sabe que a operação está fora quando o emitente está.
        fora = ctx.cmun_emit not in regras.AREA_INCENTIVADA or (
            ctx.cmun_dest is not None
            and not regras.mesma_area_incentivada(ctx.cmun_dest, ctx.cmun_emit)
        )
        if fora or not ncm_permite_cbs_zero(self._ncm):
            self._regra(
                tag,
                ("UB66a-20", "1191"),
                esperado="NCM permitido e emitente e destinatário na mesma ZFM ou ALC",
                recebido=f"NCM {self._ncm}, municípios {ctx.cmun_emit} e {ctx.cmun_dest}",
            )
        processo = alc.nProcSuframa
        if alc.tpALCZFMCBS == "2" and not (processo or "").strip("0"):
            self._regra(
                f"{tag}/nProcSuframa",
                ("UB66c-10", "1192"),
                esperado="informado e diferente de zeros",
                recebido=processo,
            )
        devido = regras.valor_da_conta(base_cents, alc.pAliqEfetRegCBS_ppm)
        # Observação 1 da regra: tolerância de R$ 0,01.
        if abs(alc.vTribRegCBS_cents - devido) > 1:
            self._regra(
                f"{tag}/vTribRegCBS",
                ("UB66e-10", "1218"),
                esperado=devido,
                recebido=alc.vTribRegCBS_cents,
                codigo=CodigoErro.TRIBUTO_INCONSISTENTE,
            )

    def _pelo_cst(self, cst: tabelas.Cst, *, nfe: bool) -> None:
        # UB13-40 (monofásico exigido) é "implementação futura" nos dois ambientes.
        self._indicador("gIBSCBSMono", ligado=cst.monofasica, veda=("UB13-39", "1151"), exige=None)
        self._indicador(
            "gTransfCred",
            ligado=cst.transferencia_credito,
            veda=("UB13-44", "1131"),
            exige=("UB13-45", "1132"),
        )
        self._indicador(
            "gAjusteCompet",
            ligado=cst.ajuste_competencia,
            veda=("UB112-10", "1169"),
            exige=("UB112-20", "1170") if nfe else None,
        )
        if nfe:
            self._indicador(
                "gCredPresIBSZFM",
                ligado=cst.credito_presumido_zfm,
                veda=("UB131-20", "1134"),
                exige=("UB131-30", "1135"),
            )
        elif self._ibscbs.gCredPresIBSZFM is not None:
            self._vedado("gCredPresIBSZFM", ("UB131-10", "1138"))

    def _monofasico(self, classe: tabelas.ClassTrib) -> None:
        mono = self._ibscbs.gIBSCBSMono
        if mono is None:
            return
        ano, homologacao = self._ctx.emissao.year, self._ctx.homologacao
        # A UB95a-20 e a UB100-10 têm "Implementação em Produção em 01/03/2027" (v1.62, p. 72 e 75).
        aceita_ad_valorem = self._ctx.de_nota_anterior_a_2027 or (
            not homologacao and em_teste(self._ctx.emissao)
        )
        for nome, grupo in MONOFASICO.items():
            informado = mono.get(nome)
            tag = f"gIBSCBSMono/{nome}"
            if informado is None:
                if not classe.monofasicos or not grupo.vale_em(ano):
                    continue
                if nome == "gCBSMonoAdRem" and aceita_ad_valorem:
                    continue
                if nome == "gCBSMonoAdValorem" and homologacao and mono.get("gCBSMonoAdRem"):
                    continue
                self._exigido(tag, grupo.exigido)
                continue
            if (
                not grupo.vale_em(ano)
                and not (nome == "gCBSMonoAdRem" and homologacao)
                and not (nome == "gCBSMonoAdValorem" and aceita_ad_valorem)
            ):
                self._vedado(tag, grupo.vedado)
            for subgrupo, (exige, veda) in grupo.subgrupos.items():
                presente = subgrupo in informado
                if presente and subgrupo not in classe.monofasicos:
                    self._vedado(f"{tag}/{subgrupo}", veda)
                if not presente and subgrupo in classe.monofasicos:
                    self._exigido(f"{tag}/{subgrupo}", exige)

    def _credito_presumido(self, *, nfe: bool) -> None:
        oper = self._ibscbs.gCredPresOper
        if oper is None:
            return
        if not nfe:
            self._vedado("gCredPresOper", ("UB120-10", "1049"))
            return
        classe = self._classe
        tag = "gCredPresOper/cCredPres"
        codigo = oper.cCredPres
        # Exceções 1 (bem móvel usado) e 2 (emitente com ISUFEmit e crédito de ZFM/ALC) da UB120-20.
        excecao = self._bem_usado == "1" or (
            self._ctx.isuf_emit is not None and codigo in CREDITOS_DE_AREA_INCENTIVADA
        )
        if classe is not None and not classe.credito_presumido and not excecao:
            self._vedado("gCredPresOper", ("UB120-20", "1175"))
        credito = tabelas.credito_presumido(codigo)
        if credito is None:
            self._regra(tag, ("UB122-10", "1055"), esperado="cCredPres da tabela", recebido=codigo)
            return
        if not credito.apropria_dfe:
            self._regra(
                tag,
                ("UB122-12", "1368"),
                esperado="cCredPres que se apropria via NF",
                recebido=codigo,
            )
        for nome, ligado, veda, exige in (
            ("gIBSCredPres", credito.ibs, ("UB123-10", "1053"), ("UB123-20", "1054")),
            ("gCBSCredPres", credito.cbs, ("UB127-10", "1050"), ("UB127-20", "1058")),
        ):
            informado = getattr(oper, nome) is not None
            if informado and not ligado:
                self._vedado(f"gCredPresOper/{nome}", veda)
            if ligado and not informado:
                self._exigido(f"gCredPresOper/{nome}", exige)
        if oper.xDecPag is not None and not credito.declaracao_pagamento:
            if self._vigente(ETAPA_2):
                self._vedado("gCredPresOper/xDecPag", ("UB122a-10", "1324"))
        elif oper.xDecPag is None and credito.declaracao_pagamento and self._vigente(ETAPA_3):
            self._exigido("gCredPresOper/xDecPag", ("UB122a-20", "1325"))

    def _vigente(self, etapa: Etapa) -> bool:
        inicio = etapa.homologacao if self._ctx.homologacao else etapa.producao
        return self._ctx.emissao >= inicio


def conferir_item(
    registrar: regras.Registrar,
    item: int,
    ibscbs: Any,
    ctx: ContextoNfe,
    *,
    ncm: str,
    bem_usado: str | None = None,
) -> None:
    """Confere o `IBSCBS` do item (nomes do pedido v2, `app.contrato_v2.grupos.IbsCbsIn`); cada divergência vai para
    `registrar(codigo, item=..., tag=..., regra=..., esperado=..., recebido=...)`."""
    _Conferencia(registrar, item, ibscbs, ctx, ncm=ncm, bem_usado=bem_usado).conferir()


__all__ = [
    "DOCUMENTO",
    "MONOFASICO",
    "NT",
    "ROTULOS",
    "ROTULOS_COMPRA_GOV",
    "ROTULOS_NFCE",
    "SO_DEBITO_OU_CREDITO",
    "ContextoNfe",
    "GrupoMonofasico",
    "conferir_item",
    "conferir_suframa_do_emitente",
    "ncm_permite_cbs_zero",
]
