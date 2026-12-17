"""Exemplos oficiais do Simples, campo a campo.

Manual do PGDAS-D de 13/11/2026, capítulo 12 (exemplos 1 a 12) e item 8.1; Perguntas e Respostas, itens 5.3, 5.4 e
4.5. Os valores esperados são os impressos nos PDFs versionados em `sources/oficiais/simples-completo-2026-12-17/`.

O histórico que o exemplo não dá (meses do ano anterior fora da RBT12) entra com zero, e o ano anterior do exemplo 11
segue a tabela dele (1.500.000,00).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.tributario.simples_apuracao import ResultadoApuracao, apurar
from app.tributario.simples_previa import calcular_previa
from app.tributario.simples_receita import RegimeReceita

from tests.simples_comum import apuracao, d, estabelecimento, parcela, q, serie, totais, valores

ABC_2017 = [50_000, 30_000, 30_000, 20_000, 50_000, 20_000, 20_000, 30_000, 20_000]
ABC_2017 += [10_000, 10_000, 10_000]


def _interno(resultado: ResultadoApuracao) -> tuple[str, str, str]:
    receita = resultado.receitas[0]
    return str(receita.rbt12), str(receita.rba), str(receita.rbaa)


def test_exemplo_1_revenda_na_segunda_faixa() -> None:
    r = apurar(
        apuracao(
            "2018-01", serie("2017-12", ABC_2017), estabelecimento(parcela("revenda", 100_000))
        )
    )
    assert _interno(r) == ("300000.00", "100000.00", "300000.00")
    assert (r.parcelas[0].anexo, r.parcelas[0].faixa) == ("I", 2)
    assert r.parcelas[0].aliquota_efetiva == Decimal("5.320000")
    assert valores(r.parcelas[0]) == {
        "IRPJ": "292.60",
        "CSLL": "186.20",
        "Cofins": "677.77",
        "PIS/Pasep": "146.83",
        "CPP": "2207.80",
        "ICMS": "1808.80",
    }
    assert r.valor_devido == Decimal("5320.00")


def test_exemplo_2_revenda_e_servico() -> None:
    r = apurar(
        apuracao(
            "2018-01",
            serie("2017-12", ABC_2017),
            estabelecimento(parcela("revenda", 300_000), parcela("servico_anexo_iii", 100_000)),
        )
    )
    assert valores(r.parcelas[0]) == {
        "IRPJ": "877.80",
        "CSLL": "558.60",
        "Cofins": "2033.30",
        "PIS/Pasep": "440.50",
        "CPP": "6623.40",
        "ICMS": "5426.40",
    }
    assert valores(r.parcelas[1]) == {
        "IRPJ": "323.20",
        "CSLL": "282.80",
        "Cofins": "1135.24",
        "PIS/Pasep": "246.44",
        "CPP": "3506.72",
        "ISS": "2585.60",
    }
    assert [p.valor for p in r.parcelas] == [Decimal("15960.00"), Decimal("8080.00")]
    assert r.valor_devido == Decimal("24040.00")


def test_exemplo_3_inicio_de_atividade_mes_a_mes() -> None:
    inicio = date(2018, 1, 10)
    esperado = {
        "2018-01": ([], 10_000, "120000.00", "400.00"),
        "2018-02": ([10_000], 100_000, "120000.00", "4000.00"),
        "2018-03": ([10_000, 100_000], 100_000, "660000.00", "7400.00"),
    }
    for competencia, (antes, receita, rbt12, devido) in esperado.items():
        historico = serie(f"2018-{len(antes):02d}", antes) if antes else ()
        r = apurar(
            apuracao(
                competencia,
                historico,
                estabelecimento(parcela("revenda", receita)),
                inicio=inicio,
            )
        )
        assert str(r.receitas[0].rbt12) == rbt12
        assert r.receitas[0].proporcionalizada
        assert str(r.valor_devido) == devido
    assert valores(r.parcelas[0]) == {
        "IRPJ": "407.00",
        "CSLL": "259.00",
        "Cofins": "942.76",
        "PIS/Pasep": "204.24",
        "CPP": "3108.00",
        "ICMS": "2479.00",
    }


RECEITA_ALFA = [10_000, 30_000, 25_000, 35_000, 40_000, 60_000, 50_000, 60_000, 40_000]
RECEITA_ALFA += [50_000, 50_000, 50_000]


def _alfa(folhas: list[int]) -> ResultadoApuracao:
    return apurar(
        apuracao(
            "2018-07",
            serie("2018-06", [0] * 6 + RECEITA_ALFA, folhas=[0] * 6 + folhas),
            estabelecimento(parcela("servico_fator_r", 10_000)),
        )
    )


def test_exemplo_4_fator_r_no_anexo_iii() -> None:
    quinze, trinta = [15_000] * 5, 30_000
    r = _alfa([*quinze, trinta, 15_000, 15_000, 15_000, 30_000, 35_000, 35_000])
    assert _interno(r) == ("500000.00", "310000.00", "200000.00")
    assert r.fator_r is not None
    assert (r.fator_r.folha, r.fator_r.fator) == (d("250000.00"), Decimal("0.5"))
    assert r.parcelas[0].anexo == "III"
    assert r.parcelas[0].aliquota_efetiva == Decimal("9.972000")
    assert valores(r.parcelas[0]) == {
        "IRPJ": "39.89",
        "CSLL": "34.90",
        "Cofins": "136.02",
        "PIS/Pasep": "29.52",
        "CPP": "432.78",
        "ISS": "324.09",
    }
    assert r.valor_devido == Decimal("997.20")


def test_exemplo_5_fator_r_no_anexo_v() -> None:
    r = _alfa([10_000] * 5 + [5_000] + [10_000] * 3 + [5_000] * 3)
    assert r.fator_r is not None and r.fator_r.fator == Decimal("0.2")
    assert r.parcelas[0].anexo == "V"
    assert valores(r.parcelas[0]) == {
        "IRPJ": "420.48",
        "CSLL": "262.80",
        "Cofins": "261.40",
        "PIS/Pasep": "56.59",
        "CPP": "417.85",
        "ISS": "332.88",
    }
    assert r.valor_devido == Decimal("1752.00")


def test_exemplo_6_interno_e_exportacao_em_bases_separadas() -> None:
    internas = [50_000] * 2 + [100_000] * 6 + [300_000, 300_000, 500_000, 200_000]
    externas = [0] * 5 + [200_000, 0, 500_000, 300_000, 0, 0, 0]
    r = apurar(
        apuracao(
            "2018-01",
            serie("2017-12", internas, externas),
            estabelecimento(
                parcela("revenda", 100_000), parcela("revenda", 50_000, exportacao=True)
            ),
        )
    )
    assert [str(x.rbt12) for x in r.receitas] == ["2000000.00", "1000000.00"]
    assert valores(r.parcelas[0]) == {
        "IRPJ": "546.43",
        "CSLL": "347.73",
        "Cofins": "1265.72",
        "PIS/Pasep": "274.21",
        "CPP": "4172.70",
        "ICMS": "3328.23",
    }
    assert r.parcelas[0].valor == Decimal("9935.02")
    assert valores(r.parcelas[1]) == {"IRPJ": "232.38", "CSLL": "147.88", "CPP": "1774.50"}
    assert r.parcelas[1].valor == Decimal("2154.76")
    assert r.valor_devido == Decimal("12089.78")


def test_exemplo_7_regime_de_caixa() -> None:
    antes = [20_000, 20_000, 20_000, 30_000, 10_000, 30_000, 20_000, 10_000, 20_000]
    antes += [10_000, 20_000, 40_000]
    r = apurar(
        apuracao(
            "2018-01",
            serie("2017-12", antes),
            estabelecimento(parcela("revenda", 60_000)),
            receita_interna=d("90000.00"),
            regime=RegimeReceita.CAIXA,
            recebida_interna=d("60000.00"),
            recebida_externa=d("0.00"),
        )
    )
    assert _interno(r) == ("250000.00", "90000.00", "250000.00")
    assert valores(r.parcelas[0]) == {
        "IRPJ": "162.49",
        "CSLL": "103.40",
        "Cofins": "376.39",
        "PIS/Pasep": "81.54",
        # O manual imprime 1.226,80, erro de digitação: 60.000 x 2,04346% (o percentual dele) = 1.226,08, e só
        # com 1.226,08 as colunas somam o total impresso, 2.954,40.
        "CPP": "1226.08",
        "ICMS": "1004.50",
    }
    assert r.valor_devido == Decimal("2954.40")


ANO_2017 = [0] * 6 + [500_000, 100_000, 100_000, 500_000, 150_000, 150_000]


def _percentuais_por_trecho(r: ResultadoApuracao) -> list[str]:
    return [passo for passo in r.parcelas[0].passos if passo.startswith("trecho")]


def test_exemplo_8_acima_do_sublimite_com_redistribuicao_do_iss() -> None:
    r = apurar(
        apuracao(
            "2018-07",
            serie("2018-06", ANO_2017 + [500_000] * 6),
            estabelecimento(parcela("servico_anexo_iii", 1_000_000)),
        )
    )
    assert _interno(r) == ("4500000.00", "4000000.00", "1500000.00")
    assert _percentuais_por_trecho(r) == [
        "trecho normal: receita 600000.00",
        "trecho acima_do_sublimite: receita 400000.00",
    ]
    p1 = ["39457.20", "17087.06", "19161.59", "4148.32", "38343.91", "30000.00"]
    p2 = ["26248.50", "11342.17", "12594.06", "2726.45", "24952.21", "20000.00"]
    nomes = ["IRPJ", "CSLL", "Cofins", "PIS/Pasep", "CPP", "ISS"]
    passos = list(r.parcelas[0].passos)
    for nome, um, dois in zip(nomes, p1, p2, strict=True):
        linhas = [passo for passo in passos if passo.startswith(f"{nome} = ")]
        assert [linha.rsplit(" = ", 1)[1] for linha in linhas] == [um, dois], nome
    assert valores(r.parcelas[0]) == {
        nome: str(d(um) + d(dois)) for nome, um, dois in zip(nomes, p1, p2, strict=True)
    }
    assert r.valor_devido == Decimal("246061.47")
    sublimite = next(x for x in r.limites if x.teto == "sublimite" and x.mercado == "interno")
    assert (sublimite.excesso_no_mes, sublimite.vigente) == (d("400000.00"), False)
    assert sublimite.inicio_efeito == date(2019, 1, 1)


def test_exemplo_9_sublimite_de_1_8_milhao_no_acre() -> None:
    antes = [200_000, 300_000, 500_000, 300_000, 200_000, 200_000]
    r = apurar(
        apuracao(
            "2018-07",
            serie("2018-06", ANO_2017 + antes),
            estabelecimento(parcela("revenda", 300_000), uf="AC"),
        )
    )
    assert _interno(r) == ("3200000.00", "2000000.00", "1500000.00")
    p1 = ["636.45", "405.02", "1474.26", "319.38", "4860.19", "3876.58"]
    p2 = ["1272.91", "810.03", "2948.51", "638.77", "9720.38", "6331.50"]
    assert list(valores(r.parcelas[0]).values()) == [
        str(d(um) + d(dois)) for um, dois in zip(p1, p2, strict=True)
    ]
    assert r.valor_devido == Decimal("33293.98")


def test_exemplo_10_rbt12_acima_do_limite_com_o_ano_dentro_do_sublimite() -> None:
    antes = [0] * 6 + [500_000, 700_000, 300_000, 500_000, 450_000, 550_000]
    antes += [700_000, 300_000, 500_000, 500_000, 500_000, 500_000]
    r = apurar(
        apuracao(
            "2018-07",
            serie("2018-06", antes),
            estabelecimento(parcela("revenda", 100_000), uf="PE"),
        )
    )
    assert _interno(r) == ("6000000.00", "3100000.00", "3000000.00")
    assert r.parcelas[0].faixa == 6
    assert r.parcelas[0].aliquota_efetiva == Decimal("12.700000")
    assert valores(r.parcelas[0]) == {
        "IRPJ": "1714.50",
        "CSLL": "1270.00",
        "Cofins": "3590.29",
        "PIS/Pasep": "778.51",
        "CPP": "5346.70",
        "ICMS": "4303.08",
    }
    assert r.valor_devido == Decimal("17003.08")


def test_exemplo_11_impedida_de_recolher_icms_e_acima_do_limite() -> None:
    antes = [0] * 6 + [300_000, 100_000, 100_000, 500_000, 250_000, 250_000]
    antes += [0, 0, 0, 0, 300_000, 200_000, 500_000, 400_000, 400_000, 400_000]
    r = apurar(
        apuracao(
            "2018-11",
            serie("2018-10", antes),
            estabelecimento(parcela("revenda", 2_700_000), uf="RR"),
        )
    )
    assert _interno(r) == ("2700000.00", "4900000.00", "1500000.00")
    icms = next(t for t in r.parcelas[0].tributos if t.tributo == "ICMS")
    assert (icms.valor, icms.situacao) == (None, "fora_do_das")
    p1 = ["15825.33", "10070.67", "36657.23", "7941.44", "120848.00"]
    p2 = ["1501.88", "1112.50", "3145.04", "681.96", "4683.63"]
    assert list(valores(r.parcelas[0]).values()) == [
        str(d(um) + d(dois)) for um, dois in zip(p1, p2, strict=True)
    ]
    assert r.valor_devido == sum(map(d, p1 + p2))
    # O manual soma 191.342,67 + 11.125,00 = 202.467,67 (a 2ª tabela soma 11.125,01 pelas colunas).
    assert r.valor_devido == Decimal("202467.68")
    estado = next(x for x in r.limites if x.teto == "sublimite" and x.mercado == "interno")
    assert (estado.uf, estado.vigente, estado.inicio_efeito) == ("RR", True, date(2018, 11, 1))
    limite = next(x for x in r.limites if x.teto == "limite" and x.mercado == "interno")
    assert (limite.excesso_no_mes, limite.inicio_efeito) == (d("100000.00"), date(2019, 1, 1))


def test_exemplo_12_reducao_do_iss_com_piso_de_dois_por_cento() -> None:
    antes = [0] * 6 + [10_000] * 5 + [50_000] * 5 + [100_000, 100_000]
    r = apurar(
        apuracao(
            "2018-07",
            serie("2018-06", antes),
            estabelecimento(parcela("servico_anexo_iii", 100_000, q("ISS", "reducao", 50))),
        )
    )
    assert r.receitas[0].rbt12 == Decimal("500000.00")
    assert valores(r.parcelas[0]) == {
        "IRPJ": "398.88",
        "CSLL": "349.02",
        "Cofins": "1360.18",
        "PIS/Pasep": "295.17",
        "CPP": "4327.85",
        "ISS": "2000.00",
    }
    assert r.valor_devido == Decimal("8731.10")


def test_manual_8_1_aliquota_efetiva_de_9_2_por_cento() -> None:
    previa = calcular_previa(
        anexo="I", competencia="2018-01", rbt12="1500000", receita_mes="120000"
    )
    assert previa.aliquota_efetiva == Decimal("9.2000")


def test_perguntas_5_3_1_e_5_3_2_janela_da_rbt12_em_2026_e_2027() -> None:
    """Mesma série de doze meses: 220 mil até 2026 e 225 mil com a defasagem de 2027 (em milhares, PA julho).

    O PDF não imprime a receita de junho do ano anterior: 25 mil é o que falta para os R$ 225.000,00 que ele dá.
    """
    de_junho_a_junho = [25, 15, 15, 15, 15, 25, 25, 30, 20, 20, 10, 10, 20]
    for ano, esperado in ((2026, "220000.00"), (2027, "225000.00")):
        historico = serie(f"{ano}-06", [0] * 5 + [v * 1000 for v in de_junho_a_junho])
        r = apurar(apuracao(f"{ano}-07", historico, estabelecimento(parcela("revenda", 25_000))))
        assert str(r.receitas[0].rbt12) == esperado
        assert len(r.receitas[0].janela) == 12
    assert r.receitas[0].janela[0] == "2026-06"
    assert r.receitas[0].janela[-1] == "2027-05"


def test_perguntas_5_3_1_valor_do_exemplo() -> None:
    antes = [15, 15, 15, 15, 25, 25, 30, 20, 20, 10, 10, 20]
    historico = serie("2026-06", [0] * 6 + [v * 1000 for v in antes])
    r = apurar(apuracao("2026-07", historico, estabelecimento(parcela("revenda", 25_000))))
    assert r.valor_devido == Decimal("1150.00")


def test_perguntas_5_4_1_inicio_de_atividade_em_2026() -> None:
    for competencia, antes, receita, esperado in (
        ("2026-07", [], 9_000, "108000.00"),
        ("2026-08", [9_000], 40_000, "108000.00"),
        ("2026-09", [9_000, 40_000], 6_000, "294000.00"),
        ("2026-10", [0, 0, 60_000], 50_000, "240000.00"),
    ):
        historico = serie(f"2026-{6 + len(antes):02d}", antes) if antes else ()
        pedido = apuracao(
            competencia,
            historico,
            estabelecimento(parcela("revenda", receita)),
            inicio=date(2026, 7, 1),
        )
        assert str(apurar(pedido).receitas[0].rbt12) == esperado


def test_perguntas_5_4_2_inicio_de_atividade_em_2027() -> None:
    receitas = [8_000, 7_000, 9_000, 5_000]
    for indice, esperado in enumerate((None, None, "96000.00", "90000.00")):
        competencia = f"2027-{3 + indice:02d}"
        historico = serie(f"2027-{2 + indice:02d}", receitas[:indice]) if indice else ()
        r = apurar(
            apuracao(
                competencia,
                historico,
                estabelecimento(parcela("revenda", receitas[indice])),
                inicio=date(2027, 3, 2),
            )
        )
        rbt12 = r.receitas[0].rbt12
        assert (None if rbt12 is None else str(rbt12)) == esperado
        assert r.parcelas[0].faixa == 1
        assert r.valor_devido == Decimal(receitas[indice]) * 4 / 100


def test_perguntas_4_5_sublimite_proporcional_no_ano_de_inicio() -> None:
    """Delta e Gama, abertas em 13/09/2018: sublimite de R$ 1,2 milhão (300 mil x 4 meses)."""
    inicio = date(2018, 9, 13)
    delta = apurar(
        apuracao(
            "2018-12",
            serie("2018-11", [300_000, 300_000, 400_000]),
            estabelecimento(parcela("revenda", 300_000)),
            inicio=inicio,
        )
    )
    linha = next(x for x in delta.limites if x.teto == "sublimite" and x.mercado == "interno")
    assert (linha.valor_teto, linha.acumulado) == (d("1200000.00"), d("1300000.00"))
    assert (linha.vigente, linha.inicio_efeito) == (False, date(2019, 1, 1))
    assert "ICMS" in totais(delta)

    gama = apurar(
        apuracao(
            "2018-10",
            serie("2018-09", [700_000]),
            estabelecimento(parcela("revenda", 800_000)),
            inicio=inicio,
        )
    )
    linha = next(x for x in gama.limites if x.teto == "sublimite" and x.mercado == "interno")
    assert (linha.vigente, linha.inicio_efeito) == (True, inicio)
    assert "ICMS" not in totais(gama)
    assert "retroage a 2018-09-13" in gama.avisos[0]
