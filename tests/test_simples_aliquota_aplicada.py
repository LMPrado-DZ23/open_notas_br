"""Alíquota efetiva (art. 18, §1º-A) e alíquota aplicada (a que multiplica a receita) são campos diferentes.

A efetiva é a da faixa: `(RBT12 x nominal - parcela a deduzir) / RBT12`. A aplicada é a soma dos percentuais efetivos
dos tributos que entram no DAS, ponderada pelos trechos quando há excesso; difere da efetiva na 6ª faixa, no teto do
ISS, no excesso, na ST e na monofásica. Prova-se:

- na prévia, `valor_devido == arredondar(receita x aplicada / 100)` (um arredondamento, sobre a fração), e o passo 4
  mostra a taxa e a conta;
- na apuração, `valor` é a soma de cada tributo arredondado ao centavo (ADR 0044, decisão 1): fica a no máximo meio
  centavo por tributo e trecho de `receita x aplicada / 100`. No exemplo 6 do manual a diferença aparece (9.935,02, e
  não 9.935,00), e é por isso que o PGDAS-D não fecha com o arredondamento do total.
"""

from __future__ import annotations

import inspect
from decimal import Decimal
from fractions import Fraction

import pytest
from app.tributario.simples import arredondar_centavo
from app.tributario.simples_apuracao import ParcelaApurada, ResultadoApuracao, SituacaoTributo
from app.tributario.simples_previa import calcular_previa

import tests.test_simples_exemplos_oficiais as exemplos


def _aplicado(receita: Decimal, aplicada: Decimal) -> Decimal:
    return arredondar_centavo(Fraction(receita) * Fraction(aplicada) / 100)


# -- prévia ---------------------------------------------------------------------------------------------------


def test_sexta_faixa_do_anexo_i_efetiva_e_aplicada() -> None:
    """RBT12 4.000.000, mês 10.000, sublimite não excedido (caso do main): efetiva da 6ª faixa 9,55%; aplicada
    9,55% dos federais + 4,0593625% do ICMS pela 5ª faixa = 13,6093625%; 10.000 x 13,6093625% = 1.360,93625 ->
    1.360,94."""
    previa = calcular_previa(
        anexo="I",
        competencia="2026-11",
        rbt12="4000000.00",
        receita_mes="10000.00",
        sublimite_excedido=False,
    )
    assert previa.aliquota_efetiva_exata == Decimal("9.55")
    assert previa.aliquota_efetiva == Decimal("9.5500")
    assert previa.aliquota_aplicada_exata == Decimal("13.6093625")
    assert previa.aliquota_aplicada == Decimal("13.6094")
    assert previa.valor_devido == _aplicado(previa.receita_mes, previa.aliquota_aplicada_exata)
    assert previa.valor_devido == Decimal("1360.94")
    quarto = next(passo for passo in previa.passos if passo.startswith("4. "))
    assert "soma dos percentuais efetivos dos tributos no DAS = 13.6093625%" in quarto
    assert "(fração exata 1088749/80000)" in quarto
    assert "10000.00 x 13.6093625 / 100 = 1360.93625" in quarto
    assert quarto.endswith("-> 1360.94 (ROUND_HALF_UP no centavo, sobre a fração)")


def test_pela_tabela_a_aplicada_e_a_efetiva() -> None:
    previa = calcular_previa(
        anexo="I", competencia="2026-11", rbt12="300000.00", receita_mes="25000.00"
    )
    assert previa.aliquota_aplicada_exata == previa.aliquota_efetiva_exata == Decimal("5.32")
    assert previa.aliquota_aplicada == previa.aliquota_efetiva
    assert previa.valor_devido == _aplicado(previa.receita_mes, previa.aliquota_aplicada_exata)
    assert any(
        passo.startswith("4. alíquota aplicada = alíquota efetiva (passo 3)")
        for passo in previa.passos
    )


@pytest.mark.parametrize(
    "pedido",
    [
        # teto do ISS na 5ª faixa do Anexo III (nota (*)): soma igual à efetiva, partilha diferente
        {
            "anexo": "III",
            "competencia": "2026-11",
            "rbt12": "2100000.00",
            "receita_mes": "100000.00",
        },
        # ST: o ICMS sai, a aplicada fica abaixo da efetiva
        {
            "anexo": "I",
            "competencia": "2026-11",
            "rbt12": "300000.00",
            "receita_mes": "25000.00",
            "substituicao_tributaria": True,
        },
        # monofásica de 2027 em diante: saem CBS e IBS
        {
            "anexo": "II",
            "competencia": "2027-03",
            "rbt12": "900000.00",
            "receita_mes": "33333.33",
            "monofasico": True,
        },
        # excesso de sublimite no mês: dois trechos, aplicada ponderada pela razão de cada um
        {
            "anexo": "I",
            "competencia": "2026-11",
            "rbt12": "3000000.00",
            "receita_mes": "400000.00",
            "receita_acumulada_ano": "3800000.00",
            "sublimite_estadual": "3600000",
        },
        # 6ª faixa do Anexo V com teto do ISS
        {
            "anexo": "V",
            "competencia": "2026-11",
            "rbt12": "4800000.00",
            "receita_mes": "100000.00",
            "sublimite_excedido": False,
        },
    ],
    ids=["teto-iss", "st", "monofasica-2027", "dois-trechos", "sexta-v"],
)
def test_valor_devido_e_receita_vezes_aplicada(pedido: dict[str, object]) -> None:
    previa = calcular_previa(**pedido)  # type: ignore[arg-type]
    assert previa.valor_devido == _aplicado(previa.receita_mes, previa.aliquota_aplicada_exata)
    assert sum((parte.valor for parte in previa.partilha), Decimal("0")) == previa.valor_devido
    quarto = next(passo for passo in previa.passos if passo.startswith("4. "))
    assert f"x {previa.aliquota_aplicada_exata} / 100" in quarto
    if "receita_acumulada_ano" in pedido:
        assert "ponderada pela razão de cada trecho" in quarto
    if "substituicao_tributaria" in pedido:
        assert previa.aliquota_aplicada_exata < previa.aliquota_efetiva_exata


# -- apuração: os exemplos oficiais -------------------------------------------------------------------------------


def _resultados(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ResultadoApuracao]]:
    """Roda cada exemplo oficial guardando o que `apurar` devolveu."""
    guardados: list[tuple[str, ResultadoApuracao]] = []
    original = exemplos.apurar
    nome_atual = [""]

    def apurar_guardando(entrada):  # type: ignore[no-untyped-def]
        resultado = original(entrada)
        guardados.append((nome_atual[0], resultado))
        return resultado

    monkeypatch.setattr(exemplos, "apurar", apurar_guardando)
    for nome, funcao in inspect.getmembers(exemplos, inspect.isfunction):
        if nome.startswith("test_") and not inspect.signature(funcao).parameters:
            nome_atual[0] = nome
            funcao()
    return guardados


def _folga(parcela: ParcelaApurada) -> Decimal:
    tributos = [
        t
        for t in parcela.tributos
        if t.valor is not None and t.situacao is not SituacaoTributo.FORA_DO_DAS
    ]
    trechos = sum(1 for passo in parcela.passos if passo.startswith("trecho "))
    return Decimal("0.005") * len(tributos) * trechos


def test_exemplos_oficiais_valor_fica_a_meio_centavo_por_tributo_de_receita_vezes_aplicada(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resultados = _resultados(monkeypatch)
    conferidas = 0
    for nome, resultado in resultados:
        for parcela in resultado.parcelas:
            if parcela.valor is None:
                continue
            assert (
                parcela.aliquota_aplicada_exata is not None
                and parcela.aliquota_aplicada is not None
            )
            exato = Fraction(parcela.receita) * Fraction(parcela.aliquota_aplicada_exata) / 100
            assert abs(Fraction(parcela.valor) - exato) <= _folga(parcela), (
                nome,
                parcela.atividade,
            )
            assert any(passo.startswith("alíquota aplicada = soma") for passo in parcela.passos)
            conferidas += 1
    assert conferidas >= 20
    assert {nome for nome, _ in resultados} >= {
        "test_exemplo_6_interno_e_exportacao_em_bases_separadas",
        "test_exemplo_8_acima_do_sublimite_com_redistribuicao_do_iss",
    }


def test_exemplo_6_nao_fecha_no_centavo_pelo_total_e_o_motivo_e_o_arredondamento_por_tributo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exemplo 6 do manual: a revenda interna dá 9.935,02 somando cada tributo arredondado; receita x aplicada,
    arredondado uma vez, daria 9.935,00. O manual e o PGDAS-D arredondam por tributo (ADR 0044, decisão 1)."""
    resultados = dict(_resultados(monkeypatch))
    parcela = resultados["test_exemplo_6_interno_e_exportacao_em_bases_separadas"].parcelas[0]
    assert parcela.aliquota_aplicada_exata is not None
    assert parcela.valor == Decimal("9935.02")
    assert _aplicado(parcela.receita, parcela.aliquota_aplicada_exata) == Decimal("9935.00")
    assert (
        parcela.aliquota_aplicada == parcela.aliquota_efetiva
    )  # pela tabela: a diferença é só de arredondamento


def test_exemplo_8_dois_trechos_aplicada_ponderada(monkeypatch: pytest.MonkeyPatch) -> None:
    resultados = dict(_resultados(monkeypatch))
    parcela = resultados["test_exemplo_8_acima_do_sublimite_com_redistribuicao_do_iss"].parcelas[0]
    assert parcela.aliquota_aplicada_exata is not None and parcela.aliquota_efetiva is not None
    # 6ª faixa com o ISS pela 5ª e acima do sublimite: a aplicada não é a efetiva da faixa
    assert parcela.aliquota_aplicada_exata != parcela.aliquota_efetiva
    assert parcela.valor == Decimal("246061.47")
    assert any("ponderada pelos trechos" in passo for passo in parcela.passos)
