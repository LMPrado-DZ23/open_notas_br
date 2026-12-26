"""Classificação do IBS/CBS do item da NF-e (55) e da NFC-e (65) pelas tabelas oficiais.

Norma: NT 2025.002-RTC v1.61, seção 7 (`sources/oficiais/nfe-rtc-v161-2026-12-14/`); as regras daqui já estavam na
v1.53 (`sources/oficiais/insumos-2026-12-03/nfe/notas-tecnicas/`), com a implantação em produção até 14/12/2026. Só o
que sai da tabela (`app.rtc.tabelas`) e do calendário: as contas da NT (tolerância de R$ 0,01) e as regras por etapa
estão, quando conferidas, no contrato v2 (`app.contrato_v2.regras` e `regras_rtc`).

| Assunto | Regra (rejeição) |
|---|---|
| CST e cClassTrib existem, são par e cabem no modelo | UB13-10 (1020), UB14-10 (1023), UB14-20 (1024), UB14-25 (1025) |
| cClassTrib de nota de débito ou de crédito | UB14-60 (1202) |
| `gIBSCBS` vedado e exigido pelo CST | UB13-20 (1021), UB13-30 (1022) |
| diferimento | UB22-10/20 (1029, 1030), UB40-10/20 (1044, 1083), UB59-10/20 (1061, 1090) |
| redução de alíquota | UB26-10/20 (1032, 1033), UB27-10 (1034), UB45-10/20 (1007, 1074), UB46-10 (1046), UB64-10/20 (1028, 1079), UB65-10 (1063) |
| alíquota do ano e do ambiente | UB18-10 (1026), UB37-10 (1036), UB56-10/20 (1037) |
| tributação regular | UB68-10/11 (1065, 1114), UB69-10 (1066), UB70-10 (1067) |
| compra governamental | UB82a-30 (1144) |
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
- a falta de `cAtivSN`, de `tpRegimeIBSCBS` e de `gTribSN` (NT 2026.005 v1.01, §2): a NT os pede no texto, mas os deixa
  opcionais e sem rejeição; aqui só se recusa o que contraria a tabela da §2.3;
- CBS em homologação em 2026 (UB56-10, exceção 6 aceita também a alíquota de 2027, não publicada) e a CBS de 2027 em
  diante, salvo os casos de alíquota zero: a lei não dá o número;
- UB56-10/20 com CRT 2 sem `tpRegimeIBSCBS` (exceção 4) e na NFC-e de emitente em ZFM/ALC sem
  destinatário identificado (a condição 02 da exceção 3 compara os dois municípios);
- `indDoacao`: a NT da NF-e não tem regra que o compare com o `tpDoacao` do cClassTrib (a 1056 e a 1057 são do CT-e e
  dos documentos da SVRS); a compatibilidade entre `CSTReg` e `cClassTribReg` também não é regra da NT;
- compra governamental (`gCompraGov`): o pedido não a monta (409), então UB18-20, UB37-20, UB82a-10 e UB82a-20 não se
  aplicam; `gMonoDif` ("com diferimento" na tabela) não existe no leiaute da v1.61.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from app.contrato_v2.regras_rtc import ETAPA_2, ETAPA_3, Etapa
from app.core.catalogo_erros import CodigoErro
from app.nfe.base import digito_verificador
from app.rtc import regras, simples, tabelas
from app.rtc.simples import Quebra

NT = "NT 2025.002-RTC v1.61"
NT_SN = "NT 2026.005 v1.01"
#: Tributação monofásica de combustíveis: fora da tabela da §2.3 da NT 2026.005 v1.01.
CST_MONOFASICO = "620"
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
    sem_regra=frozenset({"doacao", "classificacao_cst_regular"}),
)
#: A UB116-20 (estorno exigido) é só do modelo 55.
ROTULOS_NFCE = regras.Rotulos(
    regra=ROTULOS.regra,
    reducao_vedada_sem_aliquota=False,
    reducao_compra_gov_so_com_aliquota=False,
    compra_gov_uf=True,
    sem_regra=ROTULOS.sem_regra | {"estorno_exigido"},
)

#: UB14-60 (1202): cClassTrib que só existe com um `tpNFDebito` ou `tpNFCredito`. O motor não emite nota de débito nem
#: de crédito (finNFe 5 e 6: 409), então nenhum deles é aceito.
SO_DEBITO_OU_CREDITO = frozenset(
    {"410030", "800001", "800002", "810001", "811001", "811002", "811003"}
)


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
    #: `tpRegimeIBSCBS` do emitente.
    regime_ibscbs: str | None = None
    #: `NFref/refNFe` e `refNFeSig`.
    chaves_referenciadas: tuple[str, ...] = ()

    @property
    def de_nota_anterior_a_2027(self) -> bool:
        """Exceção 1 da UB95a-20 e da UB100-10 (NT 2025.002-RTC v1.61): complementar ou devolução com NF-e ou NFC-e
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


def conferir_regime_do_emitente(registrar: regras.Registrar, crt: str, regime: str | None) -> None:
    """`tpRegimeIBSCBS` só nas situações da §2.1: "a tag não deve ser informada para situações diversas"."""
    if simples.regime_cabe(crt, regime):
        return
    registrar(
        CodigoErro.REGRA_LEIAUTE,
        tag="emit/tpRegimeIBSCBS",
        regra=f"{NT_SN}, §2.1 (p. 5): tpRegimeIBSCBS que não cabe no CRT {crt}",
        esperado=sorted(simples.REGIMES.get(crt, ())) or "ausente",
        recebido=regime,
    )


def conferir_atividade_do_simples(
    registrar: regras.Registrar, item: int, atividade: str | None, crt: str, regime: str | None
) -> None:
    """`cAtivSN` "somente quando o emitente for optante do Simples Nacional ou estiver com opção pendente" (I17d). A
    falta não é recusada: o campo é opcional no XSD e a NT não tem regra que o exija."""
    if atividade is None or simples.optante_ou_pendente(crt, regime):
        return
    registrar(
        CodigoErro.REGRA_LEIAUTE,
        item=item,
        tag="cAtivSN",
        regra=f"{NT_SN}, I17d (p. 8): só de optante do Simples Nacional ou com a opção pendente",
        esperado="ausente (CRT 3 sem tpRegimeIBSCBS)",
        recebido=atividade,
    )


def ncm_permite_cbs_zero(ncm: str) -> bool:
    """Condição 01 da exceção 3 da UB56-10 (NT 2025.002-RTC v1.61, p. 60), a mesma lista da UB66a-20.

    A CBS zero é permitida quando o NCM **não** inicia por: "a) 93 (armas e munições); b) 24 (fumos e derivados); c) 2203 a
    2208 (bebidas alcoólicas); d) 8703 (automóveis de passageiros); e) 33, exceto 3303 a 3307 (produtos de perfumaria ou
    de toucador)". Na letra e, a exceção devolve a permissão: 3303 a 3307 **são permitidos**, e o resto do capítulo 33
    (3301 e 3302) não é.
    """
    if ncm.startswith("33"):
        return "3303" <= ncm[:4] <= "3307"
    return not (ncm.startswith(("93", "24", "8703")) or "2203" <= ncm[:4] <= "2208")


def _entes_fora(ctx: ContextoNfe) -> frozenset[str]:
    """Entes que as exceções da UB18-10, da UB37-10 e da UB56-10/20 dispensam (e os que a fonte não resolve)."""
    fora: set[str] = set()
    ano = ctx.emissao.year
    if ctx.fin_nfe in {"2", "4"}:
        # Exceção 2 da UB18-10, da UB37-10 e da UB56-20; a UB56-10 (CBS de 2026) não a tem.
        fora |= {"UF", "Mun"} | ({"CBS"} if ano >= 2027 else set())
    if (ctx.crt == "2" and ctx.regime_ibscbs is None) or (ano == 2026 and ctx.homologacao):
        fora.add("CBS")
    if ctx.cmun_dest is None and ctx.cmun_emit in regras.AREA_INCENTIVADA:
        fora.add("CBS")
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
        if nfe and g is not None and g.gTribCompraGov is not None:
            self._vedado("gIBSCBS/gTribCompraGov", ("UB82a-30", "1144"))
        if g is not None and g.gCBS.gALCZFMCBS is not None:
            self._area_incentivada(g.vBC_cents, g.gCBS.gALCZFMCBS)
        if self._cst is not None:
            self._pelo_cst(self._cst, nfe=nfe)
        if self._classe is not None:
            self._monofasico(self._classe)
        self._credito_presumido(nfe=nfe)
        # §2.4: na devolução o IBSCBS espelha o item da nota do fornecedor, que tem o regime dele.
        if self._ctx.fin_nfe != "4":
            self._simples_nacional()

    def _simples_nacional(self) -> None:
        """Tabela da §2.3 (p. 6). A NT não dá rejeição a nenhuma linha e os grupos são 0-1 no XSD: recusa-se o grupo
        que ela manda **não** informar; o que falta passa, porque o autorizador o aceita (docs/DECISOES.md, ONB-103)."""
        ctx, ibscbs = self._ctx, self._ibscbs
        if ctx.crt == "4":
            self._fora_da_tabela("", "o MEI não informa o grupo IBSCBS", p=7)
            return
        sn, g = ibscbs.gTribSN, ibscbs.gIBSCBS
        if ibscbs.CST == CST_MONOFASICO:
            if sn is not None:
                self._fora_da_tabela("/gTribSN", "com o CST 620, gTribSN não é preenchido", p=7)
            return
        for quebra in simples.quebras_dos_grupos(
            ctx.crt,
            ctx.regime_ibscbs,
            gibscbs=g is not None,
            gtribsn=sn is not None,
            ibs_sn=sn is not None and sn.gIBSSN is not None,
            cbs_sn=sn is not None,
        ):
            if quebra is Quebra.GIBSCBS_INDEVIDO:
                self._fora_da_tabela("/gIBSCBS", "optante sem o regime regular não informa gIBSCBS")
            elif quebra is Quebra.SIMPLES_INDEVIDO:
                self._fora_da_tabela("/gTribSN", "no regime regular, gTribSN não é informado")
            elif quebra is Quebra.IBS_DO_SIMPLES_INDEVIDO:
                self._fora_da_tabela("/gTribSN/gIBSSN", "gTribSN só com gCBSSN")
            elif sn is not None and sn.gIBSSN is None:
                self._fora_da_tabela("/gTribSN/gIBSSN", "gTribSN leva gIBSSN e gCBSSN", falta=True)
        # A NT da NF-e não data a alíquota zerada; a do CT-e, com a mesma tabela, a exige desde 2027 (§6, 06).
        if (
            (ctx.crt, ctx.regime_ibscbs) == ("2", None)
            and ctx.emissao.year >= 2027
            and g is not None
            and g.gCBS.pCBS_ppm
        ):
            self._registrar(
                CodigoErro.REGRA_LEIAUTE,
                item=self._item,
                tag="IBSCBS/gIBSCBS/gCBS/pCBS",
                regra=f"{NT_SN}, §2.3 (p. 6): excesso de sublimite sem o regime regular leva a CBS com alíquota zerada",
                esperado=0,
                recebido=g.gCBS.pCBS_ppm,
            )

    def _fora_da_tabela(self, tag: str, motivo: str, *, p: int = 6, falta: bool = False) -> None:
        ctx = self._ctx
        caso = f"CRT {ctx.crt}, tpRegimeIBSCBS {ctx.regime_ibscbs or 'ausente'}"
        self._registrar(
            CodigoErro.REGRA_LEIAUTE,
            item=self._item,
            tag=f"IBSCBS{tag}",
            regra=f"{NT_SN}, §2.3 (p. {p}): {motivo} ({caso})",
            esperado="informado" if falta else "ausente",
            recebido=None if falta else "informado",
        )

    def _comuns(self) -> None:
        ctx, ibscbs = self._ctx, self._ibscbs
        g = ibscbs.gIBSCBS
        cbs = g.gCBS if g is not None else None
        contexto = regras.Contexto(
            emissao=ctx.emissao,
            homologacao=ctx.homologacao,
            cmun_fg=ctx.cmun_dest or "",
            cmun_emit=ctx.cmun_emit,
            isuf_emit=ctx.isuf_emit,
            cnpj_emit="",
            cnpj_dest=None,
            modelo=DOCUMENTO[ctx.modelo],
        )
        regras.conferir_pelas_tabelas(
            self._das_comuns,
            self._item,
            ibscbs,
            contexto,
            ROTULOS if ctx.modelo == "55" else ROTULOS_NFCE,
            # UB13-30: exceção 1 (devolução) e 2 (CRT 1 sem tpRegimeIBSCBS); o MEI não leva o grupo IBSCBS.
            exige_gibscbs=ctx.fin_nfe != "4"
            and ctx.crt != "4"
            and (ctx.crt, ctx.regime_ibscbs) != ("1", None),
            alczfm=cbs is not None and cbs.gALCZFMCBS is not None,
            # UB56-10: exceção 5 (indTransicao408) ou exceção 3 (NCM e os dois municípios na mesma ZFM/ALC).
            cbs_zero=(cbs is not None and cbs.indTransicao408 is not None)
            or (
                ncm_permite_cbs_zero(self._ncm)
                and regras.mesma_area_incentivada(contexto.cmun_fg, ctx.cmun_emit)
            ),
            fora=_entes_fora(ctx),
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
        de_nota_anterior = self._ctx.de_nota_anterior_a_2027
        for nome, grupo in MONOFASICO.items():
            informado = mono.get(nome)
            tag = f"gIBSCBSMono/{nome}"
            if informado is None:
                if not classe.monofasicos or not grupo.vale_em(ano):
                    continue
                if nome == "gCBSMonoAdRem" and de_nota_anterior:
                    continue
                if nome == "gCBSMonoAdValorem" and homologacao and mono.get("gCBSMonoAdRem"):
                    continue
                self._exigido(tag, grupo.exigido)
                continue
            if (
                not grupo.vale_em(ano)
                and not (nome == "gCBSMonoAdRem" and homologacao)
                and not (nome == "gCBSMonoAdValorem" and de_nota_anterior)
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
    "ROTULOS_NFCE",
    "SO_DEBITO_OU_CREDITO",
    "ContextoNfe",
    "GrupoMonofasico",
    "conferir_item",
    "conferir_suframa_do_emitente",
    "ncm_permite_cbs_zero",
]
