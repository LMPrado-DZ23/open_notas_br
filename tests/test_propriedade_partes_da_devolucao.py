"""Propriedades da devolução em partes, contra contas refeitas aqui com inteiros e frações (`round` de `Fraction` é a NBR 5891).

Para qualquer nota e qualquer divisão dela: nenhuma parte é negativa, a soma das partes é a nota original, e a conta de cada
parte fica a no máximo 1 centavo da conta refeita, que é o que a `/v2` aceita na devolução (ADR-029).
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from fractions import Fraction
from typing import Any

import pytest
from app.contrato_v2.partes import PartesDoItem
from app.contrato_v2.tributos_devolucao import calcular
from app.contrato_v2.tributos_devolucao_schemas import TributosDaDevolucaoIn
from hypothesis import given
from hypothesis import strategies as st

from tests import propriedades  # noqa: F401 - registra o perfil
from tests.tributos_devolucao_comum import devolucao

QUANTIDADE = st.integers(min_value=20, max_value=9_999_999_999)  # décimos de milésimo
PRECO = st.integers(min_value=1, max_value=99_999 * 10**10)  # dez casas
ALIQUOTA = st.integers(min_value=0, max_value=350_000)
FCP = st.integers(min_value=1, max_value=40_000)
DIFERIDO = st.integers(min_value=0, max_value=1_000_000)
#: Centavos de diferença entre a nota original e a conta exata dela: o emissor pode arredondar para cima ou para baixo.
VIES = st.sampled_from(["par", "acima", "abaixo"])


@st.composite
def devolucoes(desenha: Callable[..., Any]) -> tuple[int, list[tuple[Fraction, Fraction]]]:
    """Quantidade da nota e de 2 a 20 devoluções dela, em (antes, depois), na unidade do total. Os cortes podem cair entre duas
    quantidades de 4 casas, como 1/12 de caixa."""
    total = desenha(QUANTIDADE)
    quantas = desenha(st.integers(min_value=2, max_value=20))
    cortes = desenha(st.sets(st.integers(1, total - 1), min_size=quantas - 1, max_size=quantas - 1))
    divisor = desenha(st.integers(1, 13))
    sobra = desenha(st.integers(0, divisor - 1))
    pontos = [Fraction(0), *(c + Fraction(sobra, divisor) for c in sorted(cortes)), Fraction(total)]
    return total, list(itertools.pairwise(pontos))


def _valor(exato: Fraction, vies: str = "par") -> int:
    return {"par": round(exato), "acima": -(-exato // 1), "abaixo": exato // 1}[vies]


def _texto(decimos_de_milesimo: int) -> str:
    return f"{decimos_de_milesimo // 10_000}.{decimos_de_milesimo % 10_000:04d}"


def _fracao(decimos_de_milesimo: Fraction) -> dict[str, int]:
    quantidade = decimos_de_milesimo / 10_000
    return {"numerador": quantidade.numerator, "denominador": quantidade.denominator}


def _dividir(
    dados: dict[str, Any], total: int, cortes: list[tuple[Fraction, Fraction]]
) -> list[dict]:
    return [
        PartesDoItem(a / 10_000, b / 10_000, Fraction(total, 10_000)).grupo(dados)
        for a, b in cortes
    ]


def _confere(
    partes: list[dict], original: dict[str, Any], contas: dict[str, tuple[str, int]]
) -> None:
    """`contas`: valor -> (base, alíquota em ppm)."""
    for campo in (c for c in original if c.endswith("_cents")):
        valores = [p[campo] for p in partes]
        assert min(valores) >= 0, (campo, valores)
        assert sum(valores) == original[campo], (campo, valores)
    for valor, (base, ppm) in contas.items():
        for parte in partes:
            refeita = round(Fraction(parte[base] * ppm, 1_000_000))
            assert abs(parte[valor] - refeita) <= 1, (valor, parte, refeita)


@given(devolucoes(), st.integers(0, 99_999_999), ALIQUOTA, FCP, VIES)
def test_imposto_por_aliquota(devolvidas, base, aliquota, fcp, vies) -> None:
    dados = {
        "vBC_cents": base,
        "pICMS_ppm": aliquota,
        "vICMS_cents": _valor(Fraction(base * aliquota, 10**6), vies),
        "vBCFCP_cents": base,
        "pFCP_ppm": fcp,
        "vFCP_cents": _valor(Fraction(base * fcp, 10**6), vies),
    }
    partes = _dividir(dados, *devolvidas)
    _confere(
        partes,
        dados,
        {"vICMS_cents": ("vBC_cents", aliquota), "vFCP_cents": ("vBCFCP_cents", fcp)},
    )
    assert {(p["pICMS_ppm"], p["pFCP_ppm"]) for p in partes} == {(aliquota, fcp)}


@given(devolucoes(), st.integers(0, 99_999_999), ALIQUOTA, DIFERIDO, VIES)
def test_icms_diferido_fecha_sem_tolerancia_na_diferenca(
    devolvidas, base, aliquota, diferido, vies
) -> None:
    operacao = _valor(Fraction(base * aliquota, 10**6), vies)
    adiado = _valor(Fraction(operacao * diferido, 10**6), vies)
    dados = {
        "vBC_cents": base,
        "pICMS_ppm": aliquota,
        "vICMSOp_cents": operacao,
        "pDif_ppm": diferido,
        "vICMSDif_cents": adiado,
        "vICMS_cents": operacao - adiado,
    }
    partes = _dividir(dados, *devolvidas)
    _confere(
        partes,
        dados,
        {
            "vICMSOp_cents": ("vBC_cents", aliquota),
            "vICMSDif_cents": ("vICMSOp_cents", diferido),
        },
    )
    assert all(p["vICMS_cents"] == p["vICMSOp_cents"] - p["vICMSDif_cents"] for p in partes)


@given(devolucoes(), PRECO, VIES)
def test_valor_do_produto_com_dez_casas_no_preco(devolvidas, preco, vies) -> None:
    total, cortes = devolvidas
    exato = Fraction(total * preco, 10**12)  # centavos
    dados = {
        "qCom_dec": _texto(total),
        "vUnCom_dec": f"{preco // 10**10}.{preco % 10**10:010d}",
        "vProd_cents": _valor(exato, vies),
    }
    partes = _dividir(dados, total, cortes)
    assert sum(p["vProd_cents"] for p in partes) == dados["vProd_cents"]
    for parte, (a, b) in zip(partes, cortes, strict=True):
        assert parte["qCom_dec"] == _texto(b // 1 - a // 1)
        ate_aqui, antes = (dados["vProd_cents"] * ponto // total for ponto in (b, a))
        assert parte["vProd_cents"] == ate_aqui - antes >= 0


@given(
    devolucoes(), st.integers(0, 99_999_999), ALIQUOTA, ALIQUOTA, DIFERIDO, DIFERIDO, st.booleans()
)
def test_ibs_e_cbs_com_reducao_diferimento_e_devolucao(
    devolvidas, base, do_estado, da_cbs, diferido, devolvido, reduzida
) -> None:
    def ente(nome: str, aliquota: int, adia: int, devolve: int) -> dict[str, Any]:
        bruto = round(Fraction(base * aliquota, 10**6))
        adiado = round(Fraction(bruto * adia, 10**6))
        de_volta = round(Fraction((bruto - adiado) * devolve, 10**6))
        grupo: dict[str, Any] = {f"v{nome}_cents": bruto - adiado - de_volta}
        if adia:
            grupo["gDif"] = {"pDif_ppm": adia, "vDif_cents": adiado}
        if devolve:
            grupo["gDevTrib"] = {"pDevTrib_ppm": devolve, "vDevTrib_cents": de_volta}
        if reduzida:
            grupo |= {
                f"p{nome}_ppm": min(aliquota * 2, 10**6),
                "gRed": {"pRedAliq_ppm": 500_000, "pAliqEfet_ppm": aliquota},
            }
        else:
            grupo[f"p{nome}_ppm"] = aliquota
        return grupo

    dados = {
        "vBC_cents": base,
        "gIBSUF": ente("IBSUF", do_estado, diferido, 0),
        "gIBSMun": ente("IBSMun", do_estado // 2, 0, devolvido),
        "gCBS": ente("CBS", da_cbs, diferido, devolvido),
    }
    dados["vIBS_cents"] = dados["gIBSUF"]["vIBSUF_cents"] + dados["gIBSMun"]["vIBSMun_cents"]
    partes = [p["gIBSCBS"] for p in _dividir({"gIBSCBS": dados}, *devolvidas)]
    _confere(partes, dados, {})
    for grupo, aliquota in (
        ("gIBSUF", do_estado),
        ("gIBSMun", do_estado // 2),
        ("gCBS", da_cbs),
    ):
        _confere([p[grupo] for p in partes], dados[grupo], {})
        for parte in partes:
            g = parte[grupo]
            tirado = g.get("gDif", {}).get("vDif_cents", 0) + g.get("gDevTrib", {}).get(
                "vDevTrib_cents", 0
            )
            refeita = round(Fraction(parte["vBC_cents"] * aliquota, 10**6))
            assert abs(g[f"v{grupo[1:]}_cents"] + tirado - refeita) <= 1
    for subgrupo, valor in (("gDif", "vDif_cents"), ("gDevTrib", "vDevTrib_cents")):
        for ente_ in ("gIBSUF", "gIBSMun", "gCBS"):
            if subgrupo in dados[ente_]:
                valores = [p[ente_][subgrupo][valor] for p in partes]
                assert min(valores) >= 0
                assert sum(valores) == dados[ente_][subgrupo][valor]


@given(devolucoes(), PRECO, st.integers(0, 1_000_000), st.integers(0, 99_999_999), ALIQUOTA)
def test_desconto_e_frete_rateados_na_devolucao_inteira(
    devolvidas, preco, desconto_ppm, frete, aliquota
) -> None:
    """Pela conta completa, com a conferência da `/v2` em cada parte."""
    total, cortes = devolvidas
    produto = round(Fraction(total * preco, 10**12))
    desconto = produto * desconto_ppm // 1_000_000
    base = produto - desconto + frete
    zerado = {"CST": "99", "vBC_cents": base, "pPIS_ppm": 16_500}
    original = {
        "cProd": "SKU1",
        "xProd": "Produto ficticio",
        "NCM": "61091000",
        "CFOP": "5102",
        "uCom": "UN",
        "qCom_dec": _texto(total),
        "vUnCom_dec": f"{preco // 10**10}.{preco % 10**10:010d}",
        "indTot": "1",
        "vProd_cents": produto,
        "vDesc_cents": desconto,
        "vFrete_cents": frete,
        "ICMS": {
            "orig": "0",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": base,
            "pICMS_ppm": aliquota,
            "vICMS_cents": round(Fraction(base * aliquota, 10**6)),
        },
        "PIS": zerado | {"vPIS_cents": round(Fraction(base * 16_500, 10**6))},
        "COFINS": {
            "CST": "99",
            "vBC_cents": base,
            "pCOFINS_ppm": 76_000,
            "vCOFINS_cents": round(Fraction(base * 76_000, 10**6)),
        },
    }
    nota = {"itens": [original], "dhEmi": "2026-12-10T10:00:00-03:00", "indFinal": "0"}
    itens, valor = [], 0
    for antes, depois in cortes:
        pedido = devolucao(
            nota,
            regime="lucro_presumido",
            itens={
                "ja_devolvida_dec": None,
                "devolvida_dec": None,
                "ja_devolvida_fracao": _fracao(antes),
                "devolvida_fracao": _fracao(depois - antes),
            },
        )
        resposta = calcular(TributosDaDevolucaoIn(**pedido))
        assert resposta.v2 is not None, resposta.itens
        item = resposta.v2.itens[0]
        assert item.get("vDesc_cents", 0) <= item["vProd_cents"]
        valor += resposta.valor_da_nota_cents or 0
        itens.append(item)
    assert valor == base
    for dados, partes in (
        (original, itens),
        *((original[g], [i[g] for i in itens]) for g in ("ICMS", "PIS", "COFINS")),
    ):
        for campo in (c for c in dados if c.endswith("_cents")):
            valores = [p.get(campo, 0) for p in partes]
            assert min(valores) >= 0
            assert sum(valores) == dados[campo], campo


@given(devolucoes(), st.integers(1, 99_999_999), DIFERIDO, ALIQUOTA)
def test_reducao_da_base_e_tributacao_regular(devolvidas, base, reducao, aliquota) -> None:
    """A base de cada tributo é a da nota menos a redução dele, e a tributação regular sai da base cheia."""
    reduzida = base * reducao // 1_000_000
    do_ibs = round(Fraction((base - reduzida) * aliquota, 10**6))
    da_cbs = round(Fraction(base * aliquota, 10**6))
    dados = {
        "vBC_cents": base,
        "gRedBC": {"vRedBCIBS_cents": reduzida},
        "gIBSUF": {"pIBSUF_ppm": aliquota, "vIBSUF_cents": do_ibs},
        "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
        "gCBS": {"pCBS_ppm": aliquota, "vCBS_cents": da_cbs},
        "vIBS_cents": do_ibs,
        "gTribRegular": {"pAliqEfetRegCBS_ppm": aliquota, "vTribRegCBS_cents": da_cbs},
    }
    partes = [p["gIBSCBS"] for p in _dividir({"gIBSCBS": dados}, *devolvidas)]
    for grupo in ("gRedBC", "gIBSUF", "gCBS", "gTribRegular"):
        _confere([p[grupo] for p in partes], dados[grupo], {})
    for p in partes:
        do_estado = (p["vBC_cents"] - p["gRedBC"]["vRedBCIBS_cents"]) * aliquota
        assert abs(p["vIBS_cents"] - round(Fraction(do_estado, 10**6))) <= 1
        assert p["gTribRegular"]["vTribRegCBS_cents"] == p["gCBS"]["vCBS_cents"]
    exato = Fraction((base - reduzida) * aliquota, 10**6)
    sobra = max(do_ibs - exato, Fraction(0))
    base_ate_aqui = imposto_ate_aqui = 0
    for p in partes:
        base_ate_aqui += p["vBC_cents"] - p["gRedBC"]["vRedBCIBS_cents"]
        imposto_ate_aqui += p["vIBS_cents"]
        assert imposto_ate_aqui == (Fraction(base_ate_aqui * aliquota, 10**6) + sobra) // 1


@pytest.mark.parametrize(("imposto", "esperado"), [(11, [5, 6]), (9, [4, 5]), (15, [7, 8])])
def test_nota_longe_da_propria_conta_e_partida_pelo_valor(imposto, esperado) -> None:
    """R$ 1,00 a 10% não dá o imposto da nota, por 1 centavo ou mais: a parte sai do valor dela."""
    dados = {"vBC_cents": 100, "pICMS_ppm": 100_000, "vICMS_cents": imposto}
    partes = _dividir(dados, 2, [(Fraction(0), Fraction(1)), (Fraction(1), Fraction(2))])
    assert [p["vICMS_cents"] for p in partes] == esperado


def test_total_do_monofasico_que_nao_e_a_soma_e_proporcional() -> None:
    dados = {"gIBSCBSMono": {"vTotIBSMonoItem_cents": 100, "vTotCBSMonoItem_cents": 0}}
    partes = _dividir(dados, 3, [(Fraction(k), Fraction(k + 1)) for k in range(3)])
    assert [p["gIBSCBSMono"]["vTotIBSMonoItem_cents"] for p in partes] == [33, 33, 34]
