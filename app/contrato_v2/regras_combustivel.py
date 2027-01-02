"""Regras do grupo `comb` (LA) e da tributação monofásica de combustíveis: ICMS (NT 2023.001) e IBS e CBS (NT 2025.002-RTC).

Os produtos, a unidade, a exigência de `pBio` e de `origComb` e as alíquotas do ICMS saem da tabela do Portal que vigora na data
da emissão (`app.tax.tabelas_nfe`).

Fora daqui: as facultativas (660 e 378), a alíquota do ICMS diferente da tabela (N38-10, N40-10 e N44-10, revogadas) e o valor do
CST 61 (N45-10, revogada), que viram aviso (`app.contrato_v2.avisos`); o `vPart` do GLP (LA03d-10, revogada); e as alíquotas do IBS
e da CBS, que dependem de tabelas ainda não publicadas. A conta do IBS e da CBS cobrados antes (1223, 1240, 1255 e 1268; UB88a-10,
UB93a-10, UB98a-10 e UB103a-10) é de implementação futura e entra com essas tabelas. A soma dos totais é de `app.nfe.totais`.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal

from app.contrato_v2.regras import (
    CENTAVO,
    CST_MONOFASICO,
    MOC,
    NT_TIPO_2,
    PERCENTUAL,
    QUANTIDADE,
    Arvore,
    Contexto,
    Registrar,
    _centavos,
    _cfop,
    _conta,
    _dec,
    _icms,
    _lista,
    _regra,
    _texto,
)
from app.contrato_v2.regras_complementos import CFOP_VINCULADO_A_EXPORTACAO, NT_RTC
from app.core.catalogo_erros import CodigoErro
from app.nfe.totais import caminho
from app.tax.tabelas_nfe import (
    CombustivelMonofasico,
    combustivel_monofasico,
    produto_anp_existe,
)

NT_MONOFASICO = "NT 2023.001 v1.60"
GLP = "210203001"
#: LA21-20: GLP, propano e butano somam a origem nacional e a importada em separado.
GASES_LIQUEFEITOS = frozenset({GLP, "210203003", "210203004", "210203005"})
CFOP_COM_ENCERRANTE = frozenset({"5656", "5667"})
CFOP_ENTREGA_FUTURA = frozenset({"5922", "6922"})
CCLASS_COMBUSTIVEL_DESONERADO = "410013"
#: N12-110, observação 3: além dos monofásicos.
CST_TAMBEM_ACEITOS = frozenset({"40", "41", "50", "90"})
#: N41-20: no óleo diesel, o biodiesel retido é um terço da alíquota.
DIESEL_COM_RETENCAO_PARCIAL = frozenset(
    {
        "420102004", "420102005", "420105001", "820101003", "820101011", "820101012", "820101013", "820101026",
        "820101027", "820101032", "820101033", "820101034",
    }
)  # fmt: skip
#: N08-10: combustíveis com repasse interestadual do ICMS-ST.
ANP_COM_REPASSE = frozenset(
    {
        "210203001", "320101001", "320101002", "320102002", "320102001", "320102003", "320102005", "320201001",
        "320103001", "220102001", "320301001", "320103002", "820101032", "820101026", "820101027", "820101004",
        "820101005", "820101022", "820101031", "820101030", "820101014", "820101006", "820101016", "820101015",
        "820101025", "820101017", "820101018", "820101019", "820101020", "820101021", "420105001", "420101005",
        "420101004", "420102005", "420102004", "420104001", "820101033", "820101034", "420106001", "820101011",
        "820101003", "820101013", "820101012", "420106002", "830101001", "420301004", "420202001", "420301001",
        "420301002", "410103001", "410101001", "410102001", "430101004", "510101001", "510101002", "510102001",
        "510102002", "510201001", "510201003", "510301003", "510103001", "510301001",
    }
)  # fmt: skip
UM_TERCO = Decimal("0.3333")
CEM = Decimal(100)
TOLERANCIA_DA_ORIGEM = Decimal("0.1")
UM_CENTAVO = 1
#: Quantidade tributada que cada CST exige: campo, CSTs e regra. A N43a-10 também é da NFC-e, que só aceita o CST 61.
QUANTIDADE_EXIGIDA = (
    ("qBCMono", frozenset({"02", "15", "53"}), "N37a-10 (767)"),
    ("qBCMonoReten", frozenset({"15"}), "N39a-10 (768)"),
    ("qBCMonoRet", frozenset({"61"}), "N43a-10 (769)"),
)
#: Contas do `gIBSCBSMono` (UB86 a UB102): subgrupo, valor, fatores, escala e regra.
CONTAS_DO_IBS_E_DA_CBS = (
    ("gIBSMonoAdRem/gMonoPadrao", "vIBSMono", ("qBCMono", "adRemIBS"), QUANTIDADE, "UB86c-10 (1221)"),
    ("gIBSMonoAdRem/gMonoReten", "vIBSMonoReten", ("qBCMonoReten", "adRemIBSReten"), QUANTIDADE, "UB87c-10 (1222)"),
    ("gIBSMonoAdValorem/gMonoPadrao", "vIBSMonoUF", ("vBCMono", "pAliqMonoUF"), PERCENTUAL, "UB91c-10 (1232)"),
    ("gIBSMonoAdValorem/gMonoPadrao", "vIBSMonoMun", ("vBCMono", "pAliqMonoMun"), PERCENTUAL, "UB91e-10 (1233)"),
    ("gIBSMonoAdValorem/gMonoReten", "vIBSMonoReten", ("vBCMonoReten", "pAliqMonoReten"), PERCENTUAL, "UB92c-10 (1237)"),
    ("gCBSMonoAdRem/gMonoPadrao", "vCBSMono", ("qBCMono", "adRemCBS"), QUANTIDADE, "UB96c-10 (1249)"),
    ("gCBSMonoAdRem/gMonoReten", "vCBSMonoReten", ("qBCMonoReten", "adRemCBSReten"), QUANTIDADE, "UB97c-10 (1252)"),
    ("gCBSMonoAdValorem/gMonoPadrao", "vCBSMono", ("vBCMono", "pAliqMonoCBS"), PERCENTUAL, "UB101c-10 (1262)"),
    ("gCBSMonoAdValorem/gMonoReten", "vCBSMonoReten", ("vBCMonoReten", "pAliqMonoReten"), PERCENTUAL, "UB102c-10 (1265)"),
)  # fmt: skip

#: Tag, regra, valor recebido e valor esperado.
Recusa = tuple[str, str, object, object]


@dataclass(frozen=True, slots=True)
class _Item:
    ctx: Contexto
    det: Arvore
    comb: Arvore
    codigo: str
    #: `None`: o produto não está na tabela do ICMS monofásico na data da emissão.
    tabela: CombustivelMonofasico | None

    def informa(self, tag: str) -> bool:
        return self.comb.get(tag) is not None


def _do_produto(item: _Item) -> Iterator[Recusa]:
    if not produto_anp_existe(item.codigo):
        regra = f"{MOC}, LA02-10 (761): código de produto da ANP inexistente"
        yield "comb/cProdANP", regra, item.codigo, "código da Tabela de Produtos da ANP"
    partes = [tag for tag in ("pGLP", "pGNn", "pGNi") if item.informa(tag)]
    soma = sum((_dec(item.comb[tag]) for tag in partes), Decimal(0))
    if item.codigo == GLP and soma != CEM:
        regra = f"{MOC}, LA03c-20 (855): no GLP, pGLP + pGNn + pGNi deve ser 100"
        yield "comb/pGLP", regra, str(soma), "100"
    if item.codigo != GLP and partes:
        regra = f"{MOC}, LA03c-10 (461): percentual de GLP ou de gás natural só no produto {GLP}"
        yield f"comb/{partes[0]}", regra, item.codigo, GLP
    unidade = _texto(caminho(item.det, "prod", "uTrib"))
    exportacao = (item.ctx.ide["tpNF"], item.ctx.ide["idDest"]) == ("1", "3")
    if (
        item.tabela is not None
        and unidade.upper() != item.tabela.uTrib.upper()
        and not exportacao
        and _cfop(item.det) not in CFOP_VINCULADO_A_EXPORTACAO
    ):
        regra = f"{NT_MONOFASICO}, I13-20 (854): unidade tributável diferente da tabela do ICMS monofásico"
        yield "uTrib", regra, unidade, item.tabela.uTrib


def _do_encerrante(item: _Item) -> Iterator[Recusa]:
    if not item.informa("encerrante"):
        return
    if item.ctx.modelo == "55" and _cfop(item.det) not in CFOP_COM_ENCERRANTE:
        regra = f"{MOC}, LA11-20 (379): encerrante em operação que não é de venda na bomba"
        yield "comb/encerrante", regra, _cfop(item.det), sorted(CFOP_COM_ENCERRANTE)
    inicial, final = (_dec(caminho(item.comb, "encerrante", t)) for t in ("vEncIni", "vEncFin"))
    if final <= inicial:
        regra = f"{MOC}, LA16-10 (380): encerrante final não é maior que o inicial"
        yield "comb/encerrante/vEncFin", regra, str(final), f"> {inicial}"


def _dispensa_mistura_e_origem(item: _Item) -> bool:
    """Exceções comuns à LA17-20, à LA18-10 e à LA18-20. A NFC-e, fora das três, tem sempre `indFinal` 1."""
    ide = item.ctx.ide
    return (
        item.ctx.tipo_2
        or ide["finNFe"] in {"2", "4"}
        or ide["indFinal"] == "1"
        or _cfop(item.det) in CFOP_ENTREGA_FUTURA
    )


def _da_mistura_e_da_origem(item: _Item) -> Iterator[Recusa]:
    tabela, exigivel = item.tabela, not _dispensa_mistura_e_origem(item)
    preve_mistura = tabela is not None and tabela.pBio
    if item.informa("pBio") and not preve_mistura:
        regra = f"{NT_MONOFASICO}, LA17-10 (907): produto sem índice de mistura do biocombustível"
        yield "comb/pBio", regra, "informado", "ausente"
    if exigivel and preve_mistura and not item.informa("pBio"):
        regra = f"{NT_TIPO_2}, LA17-20 (908): falta o índice de mistura do biocombustível"
        yield "comb/pBio", regra, None, "informado"
    if item.informa("origComb") and tabela is None:
        regra = (
            f"{NT_MONOFASICO}, LA18-30 (747): origem em produto fora da tabela do ICMS monofásico"
        )
        yield "comb/origComb", regra, "informado", "ausente"
    com_gas_natural = any(_dec(item.comb.get(tag)) for tag in ("pGNn", "pGNi"))
    if exigivel and not item.informa("origComb"):
        if tabela is not None and tabela.origComb:
            regra = f"{NT_TIPO_2}, LA18-10 (909): falta a origem do combustível"
            yield "comb/origComb", regra, None, "informado"
        if com_gas_natural:
            regra = (
                f"{NT_TIPO_2}, LA18-20 (909): falta a origem do GLP com gás natural (pGNn ou pGNi)"
            )
            yield "comb/origComb", regra, None, "informado"


def _da_soma_das_origens(item: _Item) -> Iterator[Recusa]:
    origens = _lista(item.comb.get("origComb"))
    if item.codigo in GASES_LIQUEFEITOS:
        seq, chaves = "LA21-20", {_texto(o["indImport"]) for o in origens}
        grupos = [[o for o in origens if o["indImport"] == chave] for chave in sorted(chaves)]
    else:
        seq, grupos = "LA21-10", [origens] if origens else []
    for grupo in grupos:
        soma = sum((_dec(o["pOrig"]) for o in grupo), Decimal(0))
        if abs(soma - CEM) > TOLERANCIA_DA_ORIGEM:
            regra = f"{NT_MONOFASICO}, {seq} (958): a origem do combustível deve somar 100%"
            yield "comb/origComb/pOrig", regra, str(soma), "100"


def _do_cst(ctx: Contexto, det: Arvore, tabela: CombustivelMonofasico | None) -> Iterator[Recusa]:
    nome, icms = _icms(det)
    cst = _texto(caminho(icms, "CST"))
    produto = caminho(det, "prod", "comb", "cProdANP")
    if nome == "ICMS60" and produto in ANP_COM_REPASSE and ctx.modelo == "55":
        regra = f"{MOC}, N08-10 (858): combustível com repasse interestadual não usa o grupo ICMS60"
        yield (
            "ICMS/ICMS60",
            regra,
            produto,
            "ICMSST: CST 60 com vBCSTRet, vICMSSTRet, vBCSTDest e vICMSSTDest",
        )
    if cst in CST_MONOFASICO and tabela is None:
        regra = f"{NT_MONOFASICO}, N12-100 (959): CST do ICMS monofásico sem produto da ANP da tabela (comb/cProdANP)"
        yield "ICMS/CST", regra, cst, "comb com produto do ICMS monofásico, ou outro CST"
    if (
        tabela is not None
        and cst not in CST_MONOFASICO | CST_TAMBEM_ACEITOS
        and nome != "ICMSPrevistoPagtoAntecip"
        and ctx.tp_oper_gov != "2"
    ):
        regra = f"{NT_RTC}, N12-110 (960): produto do ICMS monofásico exige CST de combustível"
        recebido = cst or _texto(caminho(icms, "CSOSN")) or None
        yield "ICMS/CST", regra, recebido, sorted(CST_MONOFASICO | CST_TAMBEM_ACEITOS)
    for campo, exigentes, regra in QUANTIDADE_EXIGIDA:
        if cst in exigentes and caminho(icms, campo) is None:
            texto = f"{NT_MONOFASICO}, {regra}: falta a quantidade tributada"
            yield f"ICMS/{campo}", texto, None, "informado"


def _contas_do_icms(ctx: Contexto, n: int, det: Arvore, registrar: Registrar) -> None:
    """N39-10, N41-10 e N41-20: só na NF-e normal, com um centavo de tolerância."""
    _, icms = _icms(det)
    if ctx.ide["finNFe"] != "1" or _texto(caminho(icms, "CST")) not in {"02", "15"}:
        return
    parcial = caminho(det, "prod", "comb", "cProdANP") in DIESEL_COM_RETENCAO_PARCIAL
    for valor, fatores, escala, regra in (
        ("vICMSMono", ("qBCMono", "adRemICMS"), Decimal(QUANTIDADE), "N39-10 (962)"),
        (
            "vICMSMonoReten",
            ("qBCMonoReten", "adRemICMSReten"),
            QUANTIDADE * (UM_TERCO if parcial else Decimal(1)),
            "N41-20 (964): quantidade x alíquota x 0,3333" if parcial else "N41-10 (964)",
        ),
    ):
        _conta(
            registrar,
            n,
            "ICMS",
            icms,
            valor,
            fatores,
            escala,
            tolerancia=UM_CENTAVO,
            regra=f"{NT_MONOFASICO}, {regra}",
        )


def _contas_do_ibs_e_da_cbs(n: int, det: Arvore, registrar: Registrar) -> None:
    mono = caminho(det, "imposto", "IBSCBS", "gIBSCBSMono")
    for grupo, valor, fatores, escala, regra in CONTAS_DO_IBS_E_DA_CBS:
        _conta(
            registrar,
            n,
            f"IBSCBS/gIBSCBSMono/{grupo}",
            caminho(mono, *grupo.split("/")),
            valor,
            fatores,
            escala,
            tolerancia=UM_CENTAVO,
            regra=f"{NT_RTC}, {regra}",
        )
    padrao = caminho(mono, "gIBSMonoAdValorem", "gMonoPadrao")
    partes = [caminho(padrao, tag) for tag in ("vIBSMono", "vIBSMonoUF", "vIBSMonoMun")]
    informado, da_uf, do_municipio = (_dec(parte) for parte in partes)
    soma = da_uf + do_municipio
    if None not in partes and abs(informado - soma) > CENTAVO:
        registrar(
            CodigoErro.TRIBUTO_INCONSISTENTE,
            item=n,
            tag="IBSCBS/gIBSCBSMono/gIBSMonoAdValorem/gMonoPadrao/vIBSMono",
            esperado=_centavos(soma),
            recebido=_centavos(informado),
            regra=f"{NT_RTC}, UB91f-10 (1234)",
        )


def conferir(ctx: Contexto, registrar: Registrar) -> None:
    for n, det in enumerate(ctx.det, start=1):
        comb = caminho(det, "prod", "comb")
        codigo = _texto(caminho(comb, "cProdANP"))
        tabela = combustivel_monofasico(codigo, ctx.data_emissao)
        recusas = list(_do_cst(ctx, det, tabela))
        if isinstance(comb, Mapping):
            item = _Item(ctx, det, comb, codigo, tabela)
            for conferencia in (
                _do_produto,
                _do_encerrante,
                _da_mistura_e_da_origem,
                _da_soma_das_origens,
            ):
                recusas += conferencia(item)
        else:
            classe = _texto(caminho(det, "imposto", "IBSCBS", "cClassTrib"))
            if classe == CCLASS_COMBUSTIVEL_DESONERADO or classe.startswith("620"):
                regra = f"{NT_RTC}, LA01-30 (1106): cClassTrib de combustível sem o grupo comb"
                recusas.append(("prod/comb", regra, None, "informado"))
        for tag, regra, recebido, esperado in recusas:
            _regra(registrar, regra, item=n, tag=tag, recebido=recebido, esperado=esperado)
        _contas_do_icms(ctx, n, det, registrar)
        _contas_do_ibs_e_da_cbs(n, det, registrar)


def conferir_codigos(ctx: Contexto, registrar: Registrar) -> None:
    """Só o CST, o produto da ANP e as contas do item, sem o resto do grupo `comb` (`app.contrato_v2.tributos_venda`)."""
    for n, det in enumerate(ctx.det, start=1):
        tabela = combustivel_monofasico(
            _texto(caminho(det, "prod", "comb", "cProdANP")), ctx.data_emissao
        )
        for tag, regra, recebido, esperado in _do_cst(ctx, det, tabela):
            _regra(registrar, regra, item=n, tag=tag, recebido=recebido, esperado=esperado)
        _contas_do_icms(ctx, n, det, registrar)
        _contas_do_ibs_e_da_cbs(n, det, registrar)


__all__ = ["NT_MONOFASICO", "conferir", "conferir_codigos"]
