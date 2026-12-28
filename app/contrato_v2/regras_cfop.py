"""Regras da NF-e e da NFC-e que dependem da Tabela CFOP do Portal (`app/tax/cfop.py`), sobre a árvore pronta.

- 770 (I08-04, modelos 55 e 65) e 722 (X16-10): código inexistente, de grupo, fora de vigência na data de emissão ou com
  `indNFe`/`indTransp` igual a zero;
- 327 e 328: `indDevol`; 508: `indRetor` e `indRemes`; 693: `indRetor` e `indAnula`; 694: `indRetor` e `indRemes`; 698:
  `indRetor`.

Só entram as obrigatórias. Fora daqui, porque a UF decide se as aplica: 660 (`indComb`, que vira aviso), 362 (`indComb`) e 663
(`indRetor`). A 159 (`indExcIBSCBS`, NT 2026.007 v1.11) só vale para emitente sem IE, e o pedido exige a IE.

Exceções que não aparecem no código porque o pedido ainda não monta o grupo e responde 409 antes: `veicProd`, `entrega`,
`retirada` e `gCompraGov`, e as finalidades 5 e 6.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal

from app.contrato_v2.regras import (
    MOC,
    Arvore,
    Contexto,
    Registrar,
    _cfop,
    _dec,
    _icms,
    _regra,
    _texto,
)
from app.nfe.totais import caminho
from app.tax import cfop as tabela

NT_CFOP = "NT 2026.009 v1.00"
NT_RTC = "NT 2025.002-RTC v1.61"
SUL_E_SUDESTE_SEM_ES = frozenset({"PR", "RS", "SC", "MG", "RJ", "SP"})
CST_NAO_CONTRIBUINTE = frozenset({"00", "20", "40", "41", "60", "61"})
#: 508, exceção 8: a UF decide se aceita estes CST na operação interna.
CST_A_CRITERIO_DA_UF = frozenset({"02", "10"})
#: 694, exceção 10: isentas, imunes e não tributadas. O CSOSN não entra: o Simples já sai pela exceção 12.
CST_SEM_DIFAL = frozenset({"40", "41"})
CFOP_SEM_DIFAL = frozenset({"6552", "6922", "6929"})
CFOP_VENDA_A_ORDEM = frozenset({"6118", "6119", "6122", "6123"})
GAS_NATURAL = "27112100"
ENERGIA_ELETRICA = "27160000"
#: 508, exceção 5: os produtos da ANP que não são derivados de petróleo (biocombustíveis e gás natural).
ANP_FORA_DO_PETROLEO = frozenset(
    {
        "820101001", "820101010", "810102001", "810102004", "810102002", "810102003", "810101002", "810101001",
        "810101003", "220101003", "220101004", "220101002", "220101001", "220101005", "220101006", "560101001",
    }
)  # fmt: skip


#: Regra recusada, valor recebido e valor esperado.
Recusa = tuple[str, object, object]


def _tem(codigo: str, *indicadores: str) -> bool:
    return any(tabela.indicador(codigo, nome) == 1 for nome in indicadores)


def _uf_destino(ctx: Contexto) -> str | None:
    uf = caminho(ctx.destinatario, "enderDest", "UF")
    return uf if isinstance(uf, str) else None


def _aliquota_interestadual(origem: str, destino: str) -> Decimal:
    """7% do Sul e do Sudeste (menos o ES) para as demais regiões e o ES; 12% nos outros casos."""
    sete = origem in SUL_E_SUDESTE_SEM_ES and destino not in SUL_E_SUDESTE_SEM_ES
    return Decimal(7) if sete else Decimal(12)


def _saida_normal(ctx: Contexto) -> bool:
    return ctx.ide["tpNF"] == "1" and ctx.ide["finNFe"] == "1"


def _finalidade(ctx: Contexto, det: Arvore) -> Recusa | None:
    """327 e 328."""
    codigo = _cfop(det)
    devolucao = tabela.indicador(codigo, "indDevol")
    if devolucao == 1 and ctx.ide["finNFe"] not in {"2", "4"}:
        regra = f"{MOC}, I08-144 (328): CFOP de devolução em NF-e que não é de devolução"
        return regra, codigo, "CFOP com indDevol=0"
    gas = codigo in {"5949", "6949"} and caminho(det, "prod", "NCM") == GAS_NATURAL
    if devolucao == 0 and ctx.ide["finNFe"] == "4" and codigo not in {"1949", "2949"} and not gas:
        regra = f"{NT_CFOP}, I08-140 (327): NF-e de devolução com CFOP que não é de devolução"
        return regra, codigo, "CFOP com indDevol=1, 1949 ou 2949"
    return None


def _derivado_de_petroleo(det: Arvore) -> bool:
    produto = caminho(det, "prod", "comb", "cProdANP")
    return produto is not None and produto not in ANP_FORA_DO_PETROLEO


def _cst_dispensado(ctx: Contexto, det: Arvore, cst: str) -> bool:
    """508: exceções 2, 5, 6, 7, 8 e 9 e a observação do Ceará."""
    codigo = _cfop(det)
    interna = ctx.ide["idDest"] == "1"
    if cst in {"50", "51"} and ctx.ide["finNFe"] == "4":
        return True
    if cst == "50":
        return codigo in {"5949", "6949"} or _tem(codigo, "indRetor", "indRemes")
    if cst == "51":
        return codigo in {"5123", "5922", "6123", "6922"} or (
            interna and codigo in {"5906", "5907"}
        )
    if cst == "30":
        return ctx.ide["idDest"] == "2" and (
            caminho(det, "prod", "NCM") == ENERGIA_ELETRICA or _derivado_de_petroleo(det)
        )
    if cst == "90":
        return ctx.uf_emitente == "CE" and codigo in {"5403", "5405"}
    return interna and cst in CST_A_CRITERIO_DA_UF


def _nao_contribuinte(ctx: Contexto, det: Arvore) -> Recusa | None:
    """508."""
    cst = _texto(caminho(_icms(det)[1], "CST"))
    if (
        not cst
        or cst in CST_NAO_CONTRIBUINTE
        or caminho(ctx.destinatario, "indIEDest") != "9"
        or ctx.ide["tpNF"] == "0"
        or _cst_dispensado(ctx, det, cst)
    ):
        return None
    regra = f"{NT_RTC}, N12-70 (508): CST incompatível na operação com não contribuinte"
    return regra, cst, sorted(CST_NAO_CONTRIBUINTE)


def _teto_interestadual(ctx: Contexto, det: Arvore) -> Recusa | None:
    """693."""
    _, icms = _icms(det)
    destino = _uf_destino(ctx)
    if (
        ctx.ide["idDest"] != "2"
        or not _saida_normal(ctx)
        or destino is None
        or _texto(caminho(icms, "orig")) in {"1", "2", "3", "8"}
        or _cfop(det) in CFOP_VENDA_A_ORDEM
        or _tem(_cfop(det), "indRetor", "indAnula")
    ):
        return None
    teto = _aliquota_interestadual(ctx.uf_emitente, destino)
    aliquota = _dec(caminho(icms, "pICMS"))
    if aliquota <= teto:
        return None
    regra = f"{MOC}, N16-20 (693): alíquota do ICMS superior à da operação interestadual"
    return regra, str(aliquota), f"até {teto}%"


def _referencia_anterior_a_2016(ctx: Contexto) -> bool:
    return any(chave and chave[2:4] < "16" for r in ctx.nfref if (chave := _texto(r.get("refNFe"))))


def falta_icms_uf_dest(ctx: Contexto, det: Arvore) -> bool:
    """694: operação interestadual a consumidor final não contribuinte sem o grupo `ICMSUFDest`."""
    imposto = caminho(det, "imposto")
    nome, icms = _icms(det)
    exigido = (
        ctx.ide["idDest"] == "2"
        and ctx.ide["indFinal"] == "1"
        and caminho(ctx.destinatario, "indIEDest") == "9"
        and ctx.ide["tpNF"] == "1"
        and ctx.ide["finNFe"] in {"1", "4"}
        and ctx.crt not in {"1", "4"}
    )
    dispensado = (
        nome == "ICMSPart"
        or caminho(imposto, "ISSQN") is not None
        or _texto(caminho(icms, "CST")) in CST_SEM_DIFAL
        or _cfop(det) in CFOP_SEM_DIFAL
        or _tem(_cfop(det), "indRetor", "indRemes")
        or (ctx.ide["finNFe"] == "4" and _referencia_anterior_a_2016(ctx))
    )
    return exigido and not dispensado and caminho(imposto, "ICMSUFDest") is None


def _difal(ctx: Contexto, det: Arvore) -> Recusa | None:
    """694 e 698."""
    if falta_icms_uf_dest(ctx, det):
        regra = f"{NT_RTC}, NA01-20 (694): falta o grupo de ICMS para a UF de destino"
        return regra, None, "informado"
    inter = caminho(det, "imposto", "ICMSUFDest", "pICMSInter")
    destino = _uf_destino(ctx)
    if (
        inter in (Decimal(7), Decimal(12))
        and _saida_normal(ctx)
        and destino is not None
        and not _tem(_cfop(det), "indRetor")
        and inter != (esperada := _aliquota_interestadual(ctx.uf_emitente, destino))
    ):
        regra = f"{MOC}, NA09-30 (698): alíquota interestadual incompatível com as UF da operação"
        return regra, str(inter), f"{esperada}%"
    return None


#: Tag e conferência das regras de indicador, todas só do modelo 55.
POR_INDICADOR: tuple[tuple[str, Callable[[Contexto, Arvore], Recusa | None]], ...] = (
    ("CFOP", _finalidade),
    ("ICMS/CST", _nao_contribuinte),
    ("ICMS/pICMS", _teto_interestadual),
    ("ICMSUFDest", _difal),
)


def _indicadores(ctx: Contexto, n: int, det: Arvore, registrar: Registrar) -> None:
    for tag, conferencia in POR_INDICADOR:
        if (recusada := conferencia(ctx, det)) is not None:
            regra, recebido, esperado = recusada
            _regra(registrar, regra, item=n, tag=tag, recebido=recebido, esperado=esperado)


def conferir(ctx: Contexto, emissao: date, registrar: Registrar) -> None:
    for n, det in enumerate(ctx.det, start=1):
        codigo = _cfop(det)
        motivo = tabela.recusa(codigo, emissao, exige="indNFe")
        if motivo is not None:
            _regra(
                registrar,
                f"{MOC}, I08-04 (770): CFOP {motivo}",
                item=n,
                tag="CFOP",
                recebido=codigo,
                esperado="CFOP vigente da tabela, com indNFe=1",
            )
        if ctx.modelo == "55":
            _indicadores(ctx, n, det, registrar)
    do_transporte = caminho(ctx.transp, "retTransp", "CFOP")
    if ctx.modelo == "55" and do_transporte is not None:
        motivo = tabela.recusa(_texto(do_transporte), emissao, exige="indTransp")
        if motivo is not None:
            _regra(
                registrar,
                f"{MOC}, X16-10 (722): CFOP do transporte {motivo}",
                tag="transp/retTransp/CFOP",
                recebido=do_transporte,
                esperado="CFOP vigente da tabela, com indTransp=1",
            )
