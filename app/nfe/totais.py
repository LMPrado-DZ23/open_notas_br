"""Totais da NF-e/NFC-e (grupo W) somados pelo motor a partir dos itens, como as regras de validação mandam.

Fonte de cada soma (MOC 7.0, Anexo I, seção 4, grupo W, salvo indicação):

| Total | Soma de | Regra |
|---|---|---|
| `vBC`, `vICMS` | `vBC`/`vICMS` do grupo de ICMS do item | W03-20 (531), 532 |
| `vICMSDeson` | `vICMSDeson` do item | 795 |
| `vFCPUFDest`, `vICMSUFDest`, `vICMSUFRemet` | grupo `ICMSUFDest` do item | 798, 799, 800 |
| `vFCP` | `vFCP` do item | 861 |
| `vBCST`, `vST` | `vBCST`, `vICMSST` do item | 533, 534 |
| `vFCPST`, `vFCPSTRet` | `vFCPST`, `vFCPSTRet` do item | 862, 859 |
| `qBCMono`…`vICMSMonoRet` | campos homônimos do ICMS monofásico; a quantidade, com duas casas depois da soma | NT 2023.001 |
| `vProd` | `vProd` dos itens com `indTot=1` sujeitos ao ICMS ou IBS/CBS/IS | 564; NT 2025.002 W07-10 |
| `vFrete`, `vSeg`, `vDesc`, `vOutro` | campos do item (`prod`) | 535, 536, 537, 604 |
| `vII`, `vIPI`, `vIPIDevol` | `II/vII`, `IPITrib/vIPI`, `impostoDevol/IPI/vIPIDevol` | 601, 538, 863 |
| `vPIS`, `vCOFINS` | PIS/COFINS dos itens com grupo ICMS | 602, 603 |
| `vNF` | fórmula da W16-10 (NT 2023.004 v1.20) | 610 |
| `vTotTrib` | `vTotTrib` do item | W16a-10 (685) |
| `ISSQNtot` | itens com `ISSQN` | 605 a 609, 364 a 368 |
| `ISTot`, `IBSCBSTot` | grupos `IS` e `IBSCBS` do item | NT 2025.002-RTC v1.62, W31 a W59g |
| `vProdLiqTot` | `vProdLiq` dos itens (só quando algum item o informa) | NT 2026.008 v1.02, W01a-10 (1282) e W01a-20 (1283) |
| `vNFTot` | `vItem` dos itens (só quando algum item tem `vItem`) | NT 2025.002-RTC v1.62, W60-10 (1094) |

Internação (NT 2025.002-RTC v1.62, `nDPI` informado em algum item): o total `vII` é zero (W11-10, exceção) e
por isso não soma no `vNF`. O `vItem` de cada item segue a fórmula da VB01-10 (`valor_item`).

`vNF` (W16-10, NT 2023.004 v1.20): `vProd - vDesc - vICMSDeson + vST + vFCPST + vICMSMonoReten + vFrete +
vSeg + vOutro + vII + vIPI + vIPIDevol + vServ + PISST/vPIS (se indSomaPISST=1) + COFINSST/vCOFINS (se
indSomaCOFINSST=1)`. O `vICMSDeson` só é deduzido nos itens com `indDeduzDeson=1` (campo da mesma NT: 0 =
não deduz, 1 = deduz). Exceção 2 da regra: operação de importação (CFOP iniciado por 3) não é conferida —
`vnf_conferivel=False` e quem chama usa o `vNF` informado.

Campo opcional do total só aparece quando algum item tem o campo de origem: **ausência não vira zero**. Os
campos do `ISSQNtot` são `TDec_1302Opc` no XSD (zero não é aceito), então soma zero fica de fora.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal

ZERO = Decimal("0.00")
CENTESIMO = Decimal("0.01")
Arvore = Mapping[str, object]

#: Totais do `ICMSTot` que somam o campo homônimo (ou o indicado) do grupo de ICMS do item.
ICMS_OBRIGATORIOS = {
    "vBC": "vBC",
    "vICMS": "vICMS",
    "vICMSDeson": "vICMSDeson",
    "vFCP": "vFCP",
    "vBCST": "vBCST",
    "vST": "vICMSST",
    "vFCPST": "vFCPST",
    "vFCPSTRet": "vFCPSTRet",
}
#: Monofásico (NT 2023.001): só aparecem no total quando algum item tem o campo.
ICMS_MONOFASICO = (
    "qBCMono",
    "vICMSMono",
    "qBCMonoReten",
    "vICMSMonoReten",
    "qBCMonoRet",
    "vICMSMonoRet",
)
DIFAL = ("vFCPUFDest", "vICMSUFDest", "vICMSUFRemet")
#: Campos do item que vão para o `ISSQNtot` com o mesmo nome (W22b a W22f).
#: Campos do `ISSQNtot` que não são soma dos itens: vêm do pedido como vieram.
METADADOS_ISSQN = frozenset({"dCompet", "cRegTrib"})
ISSQN_HOMONIMOS = ("vDeducao", "vOutro", "vDescIncond", "vDescCond", "vISSRet")


@dataclass(frozen=True, slots=True)
class Totais:
    grupo: dict[str, object]
    #: `False` na importação (W16-10, exceção 2): o `vNF` não é conferido pela fórmula.
    vnf_conferivel: bool


def caminho(arvore: object, *tags: str) -> object | None:
    """Valor em `arvore[t1][t2]...`, ou `None` se algum nível falta."""
    atual = arvore
    for tag in tags:
        if not isinstance(atual, Mapping) or tag not in atual:
            return None
        atual = atual[tag]
    return atual


def _decimal(valor: object | None, onde: str = "") -> Decimal | None:
    """Ausência é `None`; número é `Decimal`. Qualquer outro tipo é defeito de quem montou a árvore e
    **nunca** vira zero: a soma pararia de enxergar o valor que o XML do item mostra."""
    if valor is None or isinstance(valor, Decimal):
        return valor
    raise TypeError(f"valor não numérico na soma do total {onde}: {valor!r}".replace("  ", " "))


def _ou_zero(valor: object | None) -> Decimal:
    return _decimal(valor) or ZERO


def grupo_unico(arvore: object, tag: str) -> Arvore | None:
    """Conteúdo do único filho de um grupo de escolha (`ICMS` → `{ICMS10: {...}}` → `{...}`)."""
    grupo = caminho(arvore, tag)
    if not isinstance(grupo, Mapping) or not grupo:
        return None
    filho = next(iter(grupo.values()))
    return filho if isinstance(filho, Mapping) else None


Leitor = Callable[[Arvore], object | None]


def _em(*tags: str, base: Leitor | None = None) -> Leitor:
    """Leitor de `det` → valor em `tags` (a partir de `base(det)` quando informado)."""

    def ler(det: Arvore) -> object | None:
        valor = caminho(base(det) if base is not None else det, *tags)
        _decimal(valor, "/".join(tags))
        return valor

    return ler


def _soma(itens: Iterable[Arvore], valor: Leitor) -> Decimal:
    return sum((_decimal(valor(item)) or ZERO for item in itens), ZERO)


def _algum(itens: Iterable[Arvore], valor: Leitor) -> bool:
    return any(valor(item) is not None for item in itens)


def _icms(det: Arvore) -> Arvore | None:
    return grupo_unico(caminho(det, "imposto"), "ICMS")


def _tem_issqn(det: Arvore) -> bool:
    return caminho(det, "imposto", "ISSQN") is not None


def _contribuicao(det: Arvore, tributo: str) -> object | None:
    return caminho(grupo_unico(caminho(det, "imposto"), tributo), f"v{tributo}")


def _st_somado(det: Arvore, tributo: str) -> object | None:
    grupo = caminho(det, "imposto", f"{tributo}ST")
    if caminho(grupo, f"indSoma{tributo}ST") != "1":
        return None
    return caminho(grupo, f"v{tributo}")


def _deson_deduzido(det: Arvore) -> object | None:
    icms = _icms(det)
    return caminho(icms, "vICMSDeson") if caminho(icms, "indDeduzDeson") == "1" else None


def _sujeito_icms_ibs_is(det: Arvore) -> bool:
    """W07-10 (NT 2025.002): item sujeito ao ICMS ou IBS/CBS/IS — e não ao ISSQN, que vai para vServ."""
    imposto = caminho(det, "imposto")
    tributos = ("ICMS", "IBSCBS", "IS")
    return not _tem_issqn(det) and any(caminho(imposto, t) is not None for t in tributos)


def _icms_tot(det: Sequence[Arvore], v_serv: Decimal) -> dict[str, object]:
    com_icms = [d for d in det if _icms(d) is not None]
    total: dict[str, object] = {
        tag: _soma(det, _em(campo, base=_icms)) for tag, campo in ICMS_OBRIGATORIOS.items()
    }
    for tag in DIFAL:
        if _algum(det, _em("imposto", "ICMSUFDest", tag)):
            total[tag] = _soma(det, _em("imposto", "ICMSUFDest", tag))
    for tag in ICMS_MONOFASICO:
        if _algum(det, _em(tag, base=_icms)):
            soma = _soma(det, _em(tag, base=_icms))
            # A quantidade do item tem até quatro casas; a do total, duas (NT 2023.001, W06b.1 e nota *4).
            total[tag] = soma.quantize(CENTESIMO, rounding=ROUND_HALF_EVEN)
    total["vProd"] = _soma(
        (d for d in det if caminho(d, "prod", "indTot") == "1" and _sujeito_icms_ibs_is(d)),
        lambda d: caminho(d, "prod", "vProd"),
    )
    for tag in ("vFrete", "vSeg", "vDesc", "vOutro"):
        total[tag] = _soma(det, _em("prod", tag))
    internacao = any(caminho(d, "prod", "nDPI") is not None for d in det)
    # W11-10, exceção: na internação (nDPI informado) o total do II é zero, e por isso ele não soma no vNF.
    total["vII"] = ZERO if internacao else _soma(det, lambda d: caminho(d, "imposto", "II", "vII"))
    total["vIPI"] = _soma(det, lambda d: caminho(d, "imposto", "IPI", "IPITrib", "vIPI"))
    total["vIPIDevol"] = _soma(det, lambda d: caminho(d, "impostoDevol", "IPI", "vIPIDevol"))
    total["vPIS"] = _soma(com_icms, lambda d: _contribuicao(d, "PIS"))
    total["vCOFINS"] = _soma(com_icms, lambda d: _contribuicao(d, "COFINS"))
    somados = (
        "vST",
        "vFCPST",
        "vICMSMonoReten",
        "vFrete",
        "vSeg",
        "vOutro",
        "vII",
        "vIPI",
        "vIPIDevol",
    )
    total["vNF"] = (
        _ou_zero(total["vProd"])
        - _ou_zero(total["vDesc"])
        - _soma(det, _deson_deduzido)
        + sum((_ou_zero(total.get(tag)) for tag in somados), ZERO)
        + v_serv
        + _soma(det, lambda d: _st_somado(d, "PIS"))
        + _soma(det, lambda d: _st_somado(d, "COFINS"))
    )
    if _algum(det, lambda d: caminho(d, "imposto", "vTotTrib")):
        total["vTotTrib"] = _soma(det, lambda d: caminho(d, "imposto", "vTotTrib"))
    return total


def _issqn_tot(det: Sequence[Arvore], dados: Arvore) -> dict[str, object]:
    servicos = [d for d in det if _tem_issqn(d)]
    somas = {
        "vServ": _soma(servicos, lambda d: caminho(d, "prod", "vProd")),
        "vBC": _soma(servicos, lambda d: caminho(d, "imposto", "ISSQN", "vBC")),
        "vISS": _soma(servicos, lambda d: caminho(d, "imposto", "ISSQN", "vISSQN")),
        "vPIS": _soma(servicos, lambda d: _contribuicao(d, "PIS")),
        "vCOFINS": _soma(servicos, lambda d: _contribuicao(d, "COFINS")),
    }
    for tag in ISSQN_HOMONIMOS:
        somas[tag] = _soma(servicos, _em("imposto", "ISSQN", tag))
    soma_informada = set(dados) - METADADOS_ISSQN
    if soma_informada:
        # Quem chama só passa o que não é soma; uma soma vinda de fora esconderia a dos itens.
        raise ValueError(
            f"ISSQNtot só aceita {sorted(METADADOS_ISSQN)} de fora: {sorted(soma_informada)}"
        )
    total: dict[str, object] = {tag: valor for tag, valor in somas.items() if valor != 0}
    total.update(dados)
    return total


def _soma_grupo(
    det: Sequence[Arvore],
    base: Callable[[Arvore], object | None],
    campos: Mapping[str, tuple[str, ...]],
) -> dict[str, object]:
    return {tag: _soma(det, _em(*c, base=base)) for tag, c in campos.items()}


def _ibscbs(det: Arvore) -> object | None:
    return caminho(det, "imposto", "IBSCBS")


def _mono(det: Arvore, tributo: str, grupo: str, campo: str) -> object | None:
    mono = caminho(_ibscbs(det), "gIBSCBSMono")
    for modalidade in (f"g{tributo}MonoAdRem", f"g{tributo}MonoAdValorem"):
        valor = caminho(mono, modalidade, grupo, campo)
        if valor is not None:
            return valor
    return None


def _leitor_mono(tributo: str, grupo: str, campo: str) -> Leitor:
    def ler(det: Arvore) -> object | None:
        return _mono(det, tributo, grupo, campo)

    return ler


def _ibscbs_tot(det: Sequence[Arvore]) -> dict[str, object]:
    def g(d: Arvore) -> object | None:
        return caminho(_ibscbs(d), "gIBSCBS")

    def cred(d: Arvore) -> object | None:
        return caminho(_ibscbs(d), "gCredPresOper")

    total: dict[str, object] = {"vBCIBSCBS": _soma(det, lambda d: caminho(g(d), "vBC"))}
    if _algum(det, g):
        ente = {"vDif": ("gDif", "vDif"), "vDevTrib": ("gDevTrib", "vDevTrib")}
        total["gIBS"] = {
            "gIBSUF": _soma_grupo(
                det, lambda d: caminho(g(d), "gIBSUF"), {**ente, "vIBSUF": ("vIBSUF",)}
            ),
            "gIBSMun": _soma_grupo(
                det, lambda d: caminho(g(d), "gIBSMun"), {**ente, "vIBSMun": ("vIBSMun",)}
            ),
            "vIBS": _soma(det, lambda d: caminho(g(d), "vIBS")),
            **_soma_grupo(
                det,
                cred,
                {
                    "vCredPres": ("gIBSCredPres", "vCredPres"),
                    "vCredPresCondSus": ("gIBSCredPres", "vCredPresCondSus"),
                },
            ),
        }
        total["gCBS"] = {
            **_soma_grupo(det, lambda d: caminho(g(d), "gCBS"), {**ente, "vCBS": ("vCBS",)}),
            **_soma_grupo(
                det,
                cred,
                {
                    "vCredPres": ("gCBSCredPres", "vCredPres"),
                    "vCredPresCondSus": ("gCBSCredPres", "vCredPresCondSus"),
                },
            ),
        }
    if _algum(det, lambda d: caminho(_ibscbs(d), "gIBSCBSMono")):
        total["gMono"] = {
            f"v{tributo}Mono{sufixo}": _soma(
                det, _leitor_mono(tributo, grupo, f"v{tributo}Mono{sufixo}")
            )
            for sufixo, grupo in (("", "gMonoPadrao"), ("Reten", "gMonoReten"), ("Ret", "gMonoRet"))
            for tributo in ("IBS", "CBS")
        }
    if _algum(det, lambda d: caminho(_ibscbs(d), "gEstornoCred")):
        total["gEstornoCred"] = _soma_grupo(
            det,
            lambda d: caminho(_ibscbs(d), "gEstornoCred"),
            {"vIBSEstCred": ("vIBSEstCred",), "vCBSEstCred": ("vCBSEstCred",)},
        )
    if _algum(det, lambda d: caminho(_ibscbs(d), "gTribSN")):
        total["gTribSN"] = _soma_grupo(
            det,
            lambda d: caminho(_ibscbs(d), "gTribSN"),
            {"vIBSSN": ("gIBSSN", "vIBSSN"), "vCBSSN": ("gCBSSN", "vCBSSN")},
        )
    return total


def valor_item(det: Arvore, *, com_ibs_cbs: bool = False) -> Decimal:
    """`vItem` pela VB01-10 (NT 2025.002-RTC v1.62), operação que não é faturamento direto de veículo novo.

    `vProd - vDesc - vICMSDeson (se indDeduzDeson=1) + vICMSST + vICMSMonoReten + vFCPST + vFrete + vSeg + vOutro +
    vII + vIPI + vIPIDevol + vServ + PISST/vPIS (se indSomaPISST=1) + COFINSST/vCOFINS (se indSomaCOFINSST=1)`.
    O `vServ` do item de serviço é o próprio `vProd` (W07-10): conta uma vez só.

    `com_ibs_cbs` soma também `vIBS + vCBS + vIS + vTotIBSMonoItem + vTotCBSMonoItem` (NT 2026.008 v1.02, item 1): a nota
    emitida desde 2027 (`app.nfe.vigencias.ITEM_SOMA_IBS_CBS_IS`). O `vProd` não traz esses tributos, e o `gTribSN` do
    Simples (que já está no preço) não entra.
    """
    icms = _icms(det)
    somados = (
        caminho(icms, "vICMSST"),
        caminho(icms, "vICMSMonoReten"),
        caminho(icms, "vFCPST"),
        *(caminho(det, "prod", tag) for tag in ("vFrete", "vSeg", "vOutro")),
        caminho(det, "imposto", "II", "vII"),
        caminho(det, "imposto", "IPI", "IPITrib", "vIPI"),
        caminho(det, "impostoDevol", "IPI", "vIPIDevol"),
        _st_somado(det, "PIS"),
        _st_somado(det, "COFINS"),
    )
    if com_ibs_cbs:
        ibscbs = _ibscbs(det)
        somados += (
            caminho(ibscbs, "gIBSCBS", "vIBS"),
            caminho(ibscbs, "gIBSCBS", "gCBS", "vCBS"),
            caminho(det, "imposto", "IS", "vIS"),
            caminho(ibscbs, "gIBSCBSMono", "vTotIBSMonoItem"),
            caminho(ibscbs, "gIBSCBSMono", "vTotCBSMonoItem"),
        )
    return (
        _ou_zero(caminho(det, "prod", "vProd"))
        - _ou_zero(caminho(det, "prod", "vDesc"))
        - _ou_zero(_deson_deduzido(det))
        + sum((_ou_zero(valor) for valor in somados), ZERO)
    )


def calcular(det: Sequence[Arvore], *, issqn: Arvore | None = None) -> Totais:
    """Grupo `total` a partir dos itens. `issqn` traz o que não é soma (`dCompet`, `cRegTrib`)."""
    servicos = any(_tem_issqn(d) for d in det)
    grupo: dict[str, object] = {}
    if _algum(det, lambda d: caminho(d, "prod", "vProdLiq")):
        grupo["vProdLiqTot"] = _soma(det, lambda d: caminho(d, "prod", "vProdLiq"))
    issqn_tot = _issqn_tot(det, issqn or {}) if servicos else None
    grupo["ICMSTot"] = _icms_tot(det, _decimal(caminho(issqn_tot, "vServ")) or ZERO)
    if issqn_tot is not None:
        grupo["ISSQNtot"] = issqn_tot
    if _algum(det, lambda d: caminho(d, "imposto", "IS")):
        grupo["ISTot"] = {"vIS": _soma(det, lambda d: caminho(d, "imposto", "IS", "vIS"))}
    if _algum(det, _ibscbs):
        grupo["IBSCBSTot"] = _ibscbs_tot(det)
    if _algum(det, lambda d: caminho(d, "vItem")):
        grupo["vNFTot"] = _soma(det, lambda d: caminho(d, "vItem"))
    importacao = any(str(caminho(d, "prod", "CFOP") or "").startswith("3") for d in det)
    return Totais(grupo=grupo, vnf_conferivel=not importacao)


__all__ = ["Totais", "calcular", "caminho", "grupo_unico", "valor_item"]
