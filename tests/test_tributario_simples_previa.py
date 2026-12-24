"""Prévia do Simples: valor devido, partilha por tributo, vigência e recusas com código estável.

Cada caso abaixo foi calculado à mão; a conta está no docstring do teste. Convenções:

- efetiva = (RBT12 x nominal / 100 - dedução) / RBT12 x 100; valor = receita do mês x efetiva / 100,
  arredondado uma vez ao centavo (ROUND_HALF_UP);
- parte de cada tributo = valor x percentual / 100, truncada ao centavo; o resíduo vai, um centavo por vez,
  à maior fração descartada; empate pela ordem da coluna na tabela da lei.

Pelo menos três casos por anexo: primeira faixa, faixa intermediária e limite de faixa.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest
from app.tributario import incidencia, simples_previa
from app.tributario.simples import (
    ANEXOS,
    ExcedeTeto,
    NaoSuportado,
    SemTabelaVigente,
    SimplesInvalido,
    faixas,
)
from app.tributario.simples_previa import (
    REGRA_ARREDONDAMENTO,
    FonteCorrompida,
    calcular_previa,
    montar_partilha,
    montar_vigencia,
    partilhas,
    repartir,
)

COMPETENCIA = "2026-11"


def _partes(previa: simples_previa.PreviaSimples) -> dict[str, str]:
    return {parte.tributo: str(parte.valor) for parte in previa.partilha}


def _soma(previa: simples_previa.PreviaSimples) -> Decimal:
    return sum((parte.valor for parte in previa.partilha), Decimal("0.00"))


def _previa(anexo: str, rbt12: str, receita: str, **extras: object) -> simples_previa.PreviaSimples:
    return calcular_previa(
        anexo=anexo,
        competencia=COMPETENCIA,
        rbt12=rbt12,
        receita_mes=receita,
        **extras,  # type: ignore[arg-type]
    )


class TestAnexoI:
    def test_primeira_faixa(self) -> None:
        """RBT12 120.000 (faixa 1, dedução 0): efetiva 4%. 10.000 x 4% = 400,00.
        IRPJ 5,50% = 22,00; CSLL 3,50% = 14,00; Cofins 12,74% = 50,96; PIS 2,76% = 11,04;
        CPP 41,50% = 166,00; ICMS 34,00% = 136,00. Soma 400,00, sem resíduo."""
        previa = _previa("I", "120000.00", "10000.00")
        assert previa.faixa.numero == 1
        assert previa.aliquota_efetiva == Decimal("4.0000")
        assert previa.valor_devido == Decimal("400.00")
        assert _partes(previa) == {
            "IRPJ": "22.00",
            "CSLL": "14.00",
            "Cofins": "50.96",
            "PIS/Pasep": "11.04",
            "CPP": "166.00",
            "ICMS": "136.00",
        }
        assert all(parte.ajuste_residuo == 0 for parte in previa.partilha)

    def test_faixa_intermediaria_com_residuo(self) -> None:
        """RBT12 300.000 (faixa 2): (21.900 - 5.940) / 300.000 = 5,32%. 25.000 x 5,32% = 1.330,00.
        Exatos: IRPJ 73,15; CSLL 46,55; Cofins 169,442; PIS 36,708; CPP 551,95; ICMS 452,20.
        Truncados somam 1.329,99: resíduo de 0,01 vai ao PIS (fração 0,008 > 0,002 da Cofins)."""
        previa = _previa("I", "300000.00", "25000.00")
        assert previa.aliquota_efetiva == Decimal("5.3200")
        assert previa.valor_devido == Decimal("1330.00")
        assert _partes(previa) == {
            "IRPJ": "73.15",
            "CSLL": "46.55",
            "Cofins": "169.44",
            "PIS/Pasep": "36.71",
            "CPP": "551.95",
            "ICMS": "452.20",
        }
        ajustados = [parte.tributo for parte in previa.partilha if parte.ajuste_residuo]
        assert ajustados == ["PIS/Pasep"]
        assert _soma(previa) == previa.valor_devido

    def test_limite_entre_faixa_1_e_2(self) -> None:
        """180.000,00 é o teto da faixa 1 (efetiva 4%); 180.000,01 já é faixa 2:
        (180.000,01 x 7,30% - 5.940) / 180.000,01 = 7.200,00073 / 180.000,01 = 4,0000002% → 4,0000.
        10.000 x 4,0000002% = 400,000018 → 400,00 nos dois lados."""
        no_teto = _previa("I", "180000.00", "10000.00")
        depois = _previa("I", "180000.01", "10000.00")
        assert (no_teto.faixa.numero, depois.faixa.numero) == (1, 2)
        assert no_teto.aliquota_efetiva == depois.aliquota_efetiva == Decimal("4.0000")
        assert no_teto.valor_devido == depois.valor_devido == Decimal("400.00")

    def test_sexta_faixa_sem_dizer_o_sublimite_e_recusa(self) -> None:
        """Faixa 6 do Anexo I: ICMS é traço na lei. Sem saber se o sublimite foi excedido no ano não há conta."""
        with pytest.raises(SimplesInvalido) as erro:
            _previa("I", "4000000.00", "10000.00")
        assert erro.value.codigo == "SIMPLES_SUBLIMITE_NAO_INFORMADO"
        assert "ICMS" in str(erro.value)
        assert "21, III, b" in str(erro.value)

    def test_sexta_faixa_com_sublimite_excedido_recusa(self) -> None:
        with pytest.raises(NaoSuportado) as erro:
            _previa("I", "4000000.00", "10000.00", sublimite_excedido=True)
        assert erro.value.codigo == "SIMPLES_SUBLIMITE_EXCEDIDO_NAO_SUPORTADO"
        assert erro.value.fonte_faltante is not None
        assert "art. 24" in erro.value.fonte_faltante

    def test_sexta_faixa_icms_pela_quinta_faixa(self) -> None:
        """Resolução CGSN 140/2018, art. 21, III, b. RBT12 4.000.000, mês 10.000:
        federais pela 6ª faixa: (760.000 - 378.000) / 4.000.000 = 9,55%;
        ICMS: (4.000.000 x 14,30% - 87.300) / 4.000.000 = 12,1175% x 33,50% = 4,0593625%.
        Total 13,6093625%: 10.000 x 13,6093625% = 1.360,93625 -> 1.360,94. ICMS exato 405,936... -> 405,94;
        IRPJ 1.360,94 x 9,55 x 13,5% / 13,6093625 = 128,9253... -> 128,92.

        A alíquota efetiva devolvida é a da faixa (art. 18, §1º-A), 9,55%; a soma dos percentuais efetivos dos
        tributos, 13,6093625%, é a que multiplica a receita no passo 4, como na apuração segregada (ADR 0044)."""
        previa = _previa("I", "4000000.00", "10000.00", sublimite_excedido=False)
        assert previa.faixa.numero == 6
        assert previa.aliquota_efetiva_exata == Decimal("9.55")
        assert previa.valor_devido == Decimal("1360.94")
        assert _partes(previa) == {
            "IRPJ": "128.92",
            "CSLL": "95.50",
            "Cofins": "269.98",
            "PIS/Pasep": "58.54",
            "CPP": "402.06",
            "ICMS": "405.94",
        }
        assert _soma(previa) == previa.valor_devido
        assert any(
            "6ª faixa com sublimite não excedido" in passo and "21, III, b" in passo
            for passo in previa.passos
        )
        assert any(
            "ICMS pela 5ª faixa" in passo and "12.117500%" in passo for passo in previa.passos
        )
        assert any("1360.93625 (fração exata 1088749/800)" in passo for passo in previa.passos)


class TestAnexoII:
    def test_primeira_faixa_empate_desfeito_pela_ordem_da_lei(self) -> None:
        """RBT12 100.000: efetiva 4,5%. 10.000 x 4,5% = 450,00.
        Cofins 11,51% = 51,795 e PIS 2,49% = 11,205: as duas frações descartadas valem 0,005.
        Truncados somam 449,99; o centavo vai à Cofins, que vem antes do PIS na tabela."""
        previa = _previa("II", "100000.00", "10000.00")
        assert previa.valor_devido == Decimal("450.00")
        assert _partes(previa) == {
            "IRPJ": "24.75",
            "CSLL": "15.75",
            "Cofins": "51.80",
            "PIS/Pasep": "11.20",
            "CPP": "168.75",
            "IPI": "33.75",
            "ICMS": "144.00",
        }

    def test_faixa_intermediaria(self) -> None:
        """RBT12 1.000.000 (faixa 4): (112.000 - 22.500) / 1.000.000 = 8,95%. 100.000 x 8,95% = 8.950,00.
        IRPJ 492,25; CSLL 313,25; Cofins 1.030,145; PIS 222,855; CPP 3.356,25; IPI 671,25; ICMS 2.864,00.
        Resíduo 0,01, empate 0,005 entre Cofins e PIS: vai à Cofins."""
        previa = _previa("II", "1000000.00", "100000.00")
        assert previa.faixa.numero == 4
        assert previa.aliquota_efetiva == Decimal("8.9500")
        assert previa.valor_devido == Decimal("8950.00")
        assert _partes(previa)["Cofins"] == "1030.15"
        assert _partes(previa)["PIS/Pasep"] == "222.85"
        assert _soma(previa) == Decimal("8950.00")

    def test_teto_da_quinta_faixa_com_tres_centavos_de_residuo(self) -> None:
        """RBT12 3.600.000 (teto da faixa 5): (529.200 - 85.500) / 3.600.000 = 12,325%.
        300.000 x 12,325% = 36.975,00. Frações: PIS 0,0075; IRPJ, CSLL, CPP e IPI 0,005; Cofins 0,0025;
        ICMS 0. Resíduo 0,03 → PIS, IRPJ e CSLL (empate de 0,005 desfeito pela ordem da coluna)."""
        previa = _previa("II", "3600000.00", "300000.00")
        assert previa.faixa.numero == 5
        assert previa.aliquota_efetiva == Decimal("12.3250")
        assert previa.valor_devido == Decimal("36975.00")
        assert _partes(previa) == {
            "IRPJ": "2033.63",
            "CSLL": "1294.13",
            "Cofins": "4255.82",
            "PIS/Pasep": "920.68",
            "CPP": "13865.62",
            "IPI": "2773.12",
            "ICMS": "11832.00",
        }
        ajustados = {parte.tributo for parte in previa.partilha if parte.ajuste_residuo}
        assert ajustados == {"PIS/Pasep", "IRPJ", "CSLL"}

    def test_um_centavo_depois_cai_na_sexta_faixa_e_o_icms_continua(self) -> None:
        """RBT12 3.600.000,01 (6ª faixa), mês 300.000, sublimite não excedido: o ICMS segue a fórmula da 5ª faixa
        com o RBT12 real, 12,325000006...% x 32% = 3,944%: 300.000 x 3,944% = 11.832,00, o mesmo ICMS do teto
        da 5ª faixa (teste acima). Os federais vão para a 6ª faixa: IRPJ 300.000 x 10,0000000555...% x 8,5%."""
        previa = _previa("II", "3600000.01", "300000.00", sublimite_excedido=False)
        assert previa.faixa.numero == 6
        assert _partes(previa)["ICMS"] == "11832.00"
        assert _partes(previa)["IRPJ"] == "2550.00"
        assert _soma(previa) == previa.valor_devido == Decimal("41832.00")


class TestAnexoIII:
    def test_primeira_faixa(self) -> None:
        """RBT12 150.000: efetiva 6%. 20.000 x 6% = 1.200,00. IRPJ 4% = 48,00; CSLL 3,5% = 42,00;
        Cofins 12,82% = 153,84; PIS 2,78% = 33,36; CPP 43,40% = 520,80; ISS 33,50% = 402,00.
        ISS efetivo 6 x 33,5% = 2,01% (abaixo do teto de 5%)."""
        previa = _previa("III", "150000.00", "20000.00")
        assert previa.valor_devido == Decimal("1200.00")
        assert _partes(previa) == {
            "IRPJ": "48.00",
            "CSLL": "42.00",
            "Cofins": "153.84",
            "PIS/Pasep": "33.36",
            "CPP": "520.80",
            "ISS": "402.00",
        }

    def test_faixa_intermediaria(self) -> None:
        """RBT12 500.000 (faixa 3): (67.500 - 17.640) / 500.000 = 9,972%. 40.000 x 9,972% = 3.988,80.
        Exatos: IRPJ 159,552; CSLL 139,608; Cofins 544,07232; PIS 118,06848; CPP 1.731,1392; ISS 1.296,36.
        Truncados somam 3.988,77; resíduo 0,03 → CPP (0,0092), PIS (0,00848) e CSLL (0,008)."""
        previa = _previa("III", "500000.00", "40000.00")
        assert previa.aliquota_efetiva == Decimal("9.9720")
        assert previa.valor_devido == Decimal("3988.80")
        assert _partes(previa) == {
            "IRPJ": "159.55",
            "CSLL": "139.61",
            "Cofins": "544.07",
            "PIS/Pasep": "118.07",
            "CPP": "1731.14",
            "ISS": "1296.36",
        }

    def test_teto_da_segunda_faixa(self) -> None:
        """RBT12 360.000 (teto da faixa 2): (40.320 - 9.360) / 360.000 = 8,6%. 10.000 x 8,6% = 860,00.
        IRPJ 34,40; CSLL 30,10; Cofins 14,05% = 120,83; PIS 3,05% = 26,23; CPP 373,24; ISS 32% = 275,20."""
        previa = _previa("III", "360000.00", "10000.00")
        assert previa.faixa.numero == 2
        assert previa.valor_devido == Decimal("860.00")
        assert _partes(previa) == {
            "IRPJ": "34.40",
            "CSLL": "30.10",
            "Cofins": "120.83",
            "PIS/Pasep": "26.23",
            "CPP": "373.24",
            "ISS": "275.20",
        }

    def test_quinta_faixa_abaixo_do_teto_do_iss_calcula(self) -> None:
        """RBT12 2.000.000: (420.000 - 125.640) / 2.000.000 = 14,718%; ISS 14,718 x 33,5% = 4,93053% ≤ 5%."""
        previa = _previa("III", "2000000.00", "100000.00")
        assert previa.aliquota_efetiva == Decimal("14.7180")
        assert previa.valor_devido == Decimal("14718.00")

    def test_quinta_faixa_acima_do_teto_do_iss_redistribui(self) -> None:
        """RBT12 2.100.000: 315.360 / 2.100.000 = 15,017142...%; ISS seria 5,0307%, acima de 5%.

        Nota (*) do anexo: ISS fixo em 5% e (15,017142 - 5) = 10,017142% repartido. Em 100.000: IRPJ 6,02% =
        603,032; CSLL 5,26% = 526,902; Cofins 19,28% = 1.931,305; PIS 4,18% = 418,717; CPP 65,26% = 6.537,187."""
        previa = _previa("III", "2100000.00", "100000.00")
        assert previa.valor_devido == Decimal("15017.14")
        assert _partes(previa) == {
            "IRPJ": "603.03",
            "CSLL": "526.90",
            "Cofins": "1931.30",
            "PIS/Pasep": "418.72",
            "CPP": "6537.19",
            "ISS": "5000.00",
        }
        assert _soma(previa) == previa.valor_devido
        assert any("ISS limitado a 5%" in passo for passo in previa.passos)

    def test_sexta_faixa_iss_acima_do_teto_vai_aos_federais_pela_nota(self) -> None:
        """RBT12 4.000.000, mês 100.000: federais 6ª faixa (1.320.000 - 648.000) / 4.000.000 = 16,8%; ISS pela
        5ª faixa (840.000 - 125.640) / 4.000.000 = 17,859% x 33,5% = 5,982765% > 5%: ISS 5% e o excesso
        0,982765% vai aos federais pelos percentuais da nota (*) do Anexo III, como no exemplo 8 do manual do
        PGDAS-D (6ª faixa, `test_simples_exemplos_oficiais.py`): IRPJ 16,8 x 35% + 0,982765 x 6,02% =
        5,9391624...% -> 5.939,16. A proporção dos federais da própria 6ª faixa (IRPJ 35% do excesso) daria
        6.223,97, e o exemplo oficial não fecha com ela. Total 22,782765% -> 22.782,77 (o mesmo nas duas leituras)."""
        previa = _previa("III", "4000000.00", "100000.00", sublimite_excedido=False)
        assert previa.valor_devido == Decimal("22782.77")
        assert _partes(previa) == {
            "IRPJ": "5939.16",
            "CSLL": "2571.70",
            "Cofins": "2882.52",
            "PIS/Pasep": "624.04",
            "CPP": "5765.35",
            "ISS": "5000.00",
        }
        assert any("ISS limitado a 5%" in passo and "nota (*)" in passo for passo in previa.passos)


class TestAnexoIV:
    def test_teto_da_primeira_faixa(self) -> None:
        """RBT12 180.000 (teto da faixa 1): efetiva 4,5%. 15.000 x 4,5% = 675,00.
        IRPJ 18,80% = 126,90; CSLL 15,20% = 102,60; Cofins 17,67% = 119,2725; PIS 3,83% = 25,8525;
        ISS 44,50% = 300,375. Truncados 674,99; resíduo ao ISS (fração 0,005)."""
        previa = _previa("IV", "180000.00", "15000.00")
        assert previa.faixa.numero == 1
        assert _partes(previa) == {
            "IRPJ": "126.90",
            "CSLL": "102.60",
            "Cofins": "119.27",
            "PIS/Pasep": "25.85",
            "ISS": "300.38",
        }

    def test_faixa_intermediaria(self) -> None:
        """RBT12 1.200.000 (faixa 4): (168.000 - 39.780) / 1.200.000 = 10,685%. 100.000 → 10.685,00.
        IRPJ 1.901,93; CSLL 2.051,52; Cofins 2.019,465; PIS 438,085; ISS 4.274,00. Empate → Cofins."""
        previa = _previa("IV", "1200000.00", "100000.00")
        assert previa.aliquota_efetiva == Decimal("10.6850")
        assert _partes(previa) == {
            "IRPJ": "1901.93",
            "CSLL": "2051.52",
            "Cofins": "2019.47",
            "PIS/Pasep": "438.08",
            "ISS": "4274.00",
        }

    def test_quinta_faixa_sem_arredondar_a_aliquota(self) -> None:
        """RBT12 1.900.000: 234.220 / 1.900.000 = 12,32736842...% (≤ 12,5%, ISS 4,93%).
        50.000 → 6.163,6842... → 6.163,68. Partes: IRPJ 1.158,77184; CSLL 1.183,42656; Cofins 1.114,393344;
        PIS 241,616256; ISS 2.465,472. Resíduo 0,02 → CSLL (0,00656) e PIS (0,006256)."""
        previa = _previa("IV", "1900000.00", "50000.00")
        assert previa.valor_devido == Decimal("6163.68")
        assert _partes(previa) == {
            "IRPJ": "1158.77",
            "CSLL": "1183.43",
            "Cofins": "1114.39",
            "PIS/Pasep": "241.62",
            "ISS": "2465.47",
        }

    def test_quinta_faixa_acima_do_teto_do_iss_redistribui(self) -> None:
        """RBT12 2.500.000: 366.220 / 2.500.000 = 14,6488% > 12,5%. ISS 5% e 9,6488% repartido: IRPJ 31,33% =
        3.022,969; CSLL 32% = 3.087,616; Cofins 30,13% = 2.907,183; PIS 6,54% = 631,032 (em 100.000)."""
        previa = _previa("IV", "2500000.00", "100000.00")
        assert previa.valor_devido == Decimal("14648.80")
        assert _partes(previa) == {
            "IRPJ": "3022.97",
            "CSLL": "3087.62",
            "Cofins": "2907.18",
            "PIS/Pasep": "631.03",
            "ISS": "5000.00",
        }


class TestAnexoV:
    def test_sexta_faixa_iss_acima_do_teto_sem_nota_no_anexo(self) -> None:
        """O Anexo V não tem a nota (*), mas a Resolução CGSN 140/2018, art. 21, III, a, limita todo ISS a 5%.
        RBT12 4.800.000, mês 100.000: federais (1.464.000 - 540.000) / 4.800.000 = 19,25%; ISS pela 5ª faixa
        (1.104.000 - 62.100) / 4.800.000 = 21,70625% x 23,5% = 5,10096875% -> 5%, excesso 0,10096875% aos
        federais na proporção dos da 5ª faixa, de onde veio o ISS (somam 76,5; ADR 0044, decisão 2, pela leitura
        do exemplo 8 do manual): IRPJ 19,25 x 35% + 0,10096875 x 23 / 76,5 = 6,76785...% -> 6.767,86.
        Total 24,35096875% -> 24.350,97."""
        previa = _previa("V", "4800000.00", "100000.00", sublimite_excedido=False)
        assert previa.valor_devido == Decimal("24350.97")
        assert _partes(previa) == {
            "IRPJ": "6767.86",
            "CSLL": "3000.25",
            "Cofins": "3183.31",
            "PIS/Pasep": "689.32",
            "CPP": "5710.23",
            "ISS": "5000.00",
        }

    def test_primeira_faixa(self) -> None:
        """RBT12 120.000: efetiva 15,5%. 10.000 → 1.550,00. PIS 3,05% = 47,275 e CPP 28,85% = 447,175
        empatam em 0,005; o centavo vai ao PIS (coluna anterior)."""
        previa = _previa("V", "120000.00", "10000.00")
        assert previa.valor_devido == Decimal("1550.00")
        assert _partes(previa) == {
            "IRPJ": "387.50",
            "CSLL": "232.50",
            "Cofins": "218.55",
            "PIS/Pasep": "47.28",
            "CPP": "447.17",
            "ISS": "217.00",
        }

    def test_faixa_intermediaria(self) -> None:
        """RBT12 600.000 (faixa 3): (117.000 - 9.900) / 600.000 = 17,85%. 50.000 → 8.925,00.
        IRPJ 24% = 2.142,00; CSLL 15% = 1.338,75; Cofins 14,92% = 1.331,61; PIS 3,23% = 288,2775;
        CPP 23,85% = 2.128,6125; ISS 19% = 1.695,75. Resíduo 0,01 → PIS (0,0075)."""
        previa = _previa("V", "600000.00", "50000.00")
        assert previa.aliquota_efetiva == Decimal("17.8500")
        assert _partes(previa) == {
            "IRPJ": "2142.00",
            "CSLL": "1338.75",
            "Cofins": "1331.61",
            "PIS/Pasep": "288.28",
            "CPP": "2128.61",
            "ISS": "1695.75",
        }

    def test_limite_entre_faixa_2_e_3(self) -> None:
        """360.000,00 (faixa 2): (64.800 - 4.500) / 360.000 = 16,75%. 360.000,01 (faixa 3):
        (70.200,00195 - 9.900) / 360.000,01 = 16,75000008% → 16,7500. 1.000 x 16,75% = 167,50 nos dois."""
        no_teto = _previa("V", "360000.00", "1000.00")
        depois = _previa("V", "360000.01", "1000.00")
        assert (no_teto.faixa.numero, depois.faixa.numero) == (2, 3)
        assert no_teto.aliquota_efetiva == depois.aliquota_efetiva == Decimal("16.7500")
        assert no_teto.valor_devido == depois.valor_devido == Decimal("167.50")


class TestMemoria:
    def test_memoria_traz_entradas_faixa_formula_versao_e_fontes(self) -> None:
        previa = _previa("i", "300000,00", "25000")
        assert previa.anexo == "I"
        assert previa.competencia == COMPETENCIA
        assert previa.rbt12 == Decimal("300000.00")
        assert previa.receita_mes == Decimal("25000")
        assert previa.versao_regra == "LC123-LC155-2018"
        assert str(previa.vigencia_inicio) == "2018-01-01"
        assert str(previa.vigencia_fim_exclusivo) == "2027-03-01"
        assert previa.regra_arredondamento == REGRA_ARREDONDAMENTO
        assert "art. 18" in previa.fontes[0].referencia
        assert previa.aliquota_efetiva_exata == Decimal("5.32")
        arquivos = {fonte.arquivo: fonte.sha256 for fonte in previa.fontes}
        assert arquivos["sources/oficiais/lc123/lcp123.htm"] == (
            "5f5869f49e5d62e7546e3f2e4165eb0af21cfb9b21785ab89cadb1f65742a21f"
        )
        assert set(arquivos) == {
            "sources/oficiais/lc123/lcp123.htm",
            "sources/oficiais/lc123/simples-anexos-I-a-V.json",
            "sources/oficiais/lc123/simples-partilha-anexos-I-a-V.json",
            "sources/oficiais/lc123/simples-vigencia.json",
            incidencia.ARQUIVO,
        }

    def test_passos_mostram_a_conta_com_os_numeros(self) -> None:
        passos = _previa("I", "300000.00", "25000.00").passos
        texto = "\n".join(passos)
        assert "faixa 2 do Anexo I" in texto
        assert "(300000.00 x 7.30 / 100 - 5940.00) / 300000.00 x 100 = 5.32%" in texto
        assert "exibida com 4 casas: 5.3200%" in texto
        assert "25000.00 x 5.32 / 100 = 1330 (fração exata 1330/1) -> 1330.00" in texto
        assert (
            "PIS/Pasep = 1330.00 x 2.76 / 100 = 36.7080 -> 36.71 (recebeu 0.01 do resíduo)" in texto
        )
        assert "Cofins = 1330.00 x 12.74 / 100 = 169.4420 -> 169.44\n" in texto
        assert "soma da partilha 1330.00 = valor devido 1330.00" in texto
        assert "De 180.000,01 a 360.000,00" in texto

    def test_receita_do_mes_zero_reparte_zero_sem_recusar(self) -> None:
        """Mês sem receita é fato possível: valor 0,00 e partes 0,00, com memória."""
        previa = _previa("I", "300000.00", "0")
        assert previa.valor_devido == Decimal("0.00")
        assert {parte.valor for parte in previa.partilha} == {Decimal("0.00")}


class TestRecusas:
    def test_anexo_inexistente(self) -> None:
        with pytest.raises(SimplesInvalido) as erro:
            _previa("VI", "300000.00", "1000.00")
        assert erro.value.codigo == "SIMPLES_ANEXO_INEXISTENTE"

    @pytest.mark.parametrize("competencia", ["2026-13", "2026-1", "202611", "", "2026-00"])
    def test_competencia_mal_formada(self, competencia: str) -> None:
        with pytest.raises(SimplesInvalido) as erro:
            calcular_previa(anexo="I", competencia=competencia, rbt12="1", receita_mes="1")
        assert erro.value.codigo == "SIMPLES_COMPETENCIA_INVALIDA"

    def test_competencia_da_reforma_usa_a_tabela_da_lc_214(self) -> None:
        """2027-03: LC 214/2025 art. 519 c/c art. 544, III, com o início adiado, troca os Anexos I a V. A tabela velha não serve: a
        prévia passa à redação do Anexo XVIII, com CBS e IBS na partilha e sem PIS e Cofins."""
        previa = calcular_previa(
            anexo="I", competencia="2027-03", rbt12="300000", receita_mes="1000"
        )
        assert previa.versao_regra == "CGSN196-ANEXOS-I-V-2027-2028"
        assert [parte.tributo for parte in previa.partilha] == [
            "IRPJ",
            "CSLL",
            "CBS",
            "CPP",
            "ICMS",
            "IBS",
        ]
        assert previa.fontes[0].arquivo == "sources/oficiais/insumos-2026-12-03/lc-214-2025.htm"

    def test_competencia_anterior_a_vigencia_recusa(self) -> None:
        with pytest.raises(SemTabelaVigente) as erro:
            calcular_previa(anexo="I", competencia="2017-12", rbt12="300000", receita_mes="1000")
        assert erro.value.fonte_faltante is not None
        assert "anterior a 2018-01" in erro.value.fonte_faltante

    @pytest.mark.parametrize("competencia", ["2018-01", "2026-12"])
    def test_bordas_da_vigencia_calculam(self, competencia: str) -> None:
        previa = calcular_previa(
            anexo="I", competencia=competencia, rbt12="300000", receita_mes="1000"
        )
        assert previa.valor_devido == Decimal("53.20")

    def test_rbt12_zero_recusa(self) -> None:
        with pytest.raises(SimplesInvalido, match="maior que zero"):
            _previa("I", "0", "1000")

    def test_receita_do_mes_negativa(self) -> None:
        with pytest.raises(SimplesInvalido, match="negativa"):
            _previa("I", "300000", "-1")

    def test_acima_do_teto_do_simples(self) -> None:
        with pytest.raises(ExcedeTeto) as erro:
            _previa("III", "4800000.01", "1000")
        assert erro.value.codigo == "SIMPLES_ACIMA_DO_TETO"

    @pytest.mark.parametrize(
        ("extras", "codigo", "trecho"),
        [
            ({"fator_r": Decimal("0.28")}, "SIMPLES_FATOR_R_NAO_SUPORTADO", "fator R"),
            (
                {"sublimite_estadual": Decimal("1800000")},
                "SIMPLES_SUBLIMITE_NAO_SUPORTADO",
                "sublimite",
            ),
            ({"substituicao_tributaria": True}, "SIMPLES_ST_NAO_SUPORTADA", "substituição"),
            ({"monofasico": True}, "SIMPLES_MONOFASICO_NAO_SUPORTADO", "monofásica"),
        ],
    )
    def test_combinacoes_que_o_anexo_nao_admite(
        self, extras: dict[str, object], codigo: str, trecho: str
    ) -> None:
        with pytest.raises(NaoSuportado) as erro:
            _previa("IV", "300000.00", "1000", **extras)
        assert erro.value.codigo == codigo
        assert str(erro.value).startswith("não suportado: ")
        assert trecho in str(erro.value)
        assert erro.value.fonte_faltante


class TestRepartirPropriedades:
    """Propriedades da partilha numa grade determinística (o projeto não usa hypothesis)."""

    @pytest.mark.parametrize("anexo", ANEXOS)
    def test_soma_fecha_e_nenhuma_parte_se_afasta_um_centavo(self, anexo: str) -> None:
        for numero, linha in partilhas()[anexo].faixas.items():
            if any(valor is None for _, valor in linha):
                continue
            percentuais = [(nome, valor) for nome, valor in linha if valor is not None]
            for centavos in range(0, 200_000, 997):
                total = Decimal(centavos) / 100
                partes = repartir(total, percentuais)
                assert sum((p.valor for p in partes), Decimal("0")) == total, (anexo, numero, total)
                for parte in partes:
                    assert abs(parte.valor - parte.valor_exato) < Decimal("0.01")
                    assert parte.valor >= 0
                    assert parte.ajuste_residuo in (Decimal("0.00"), Decimal("0.01"))

    def test_determinismo_independe_da_chamada(self) -> None:
        percentuais = [("A", Decimal("33.33")), ("B", Decimal("33.33")), ("C", Decimal("33.34"))]
        primeira = repartir(Decimal("0.02"), percentuais)
        segunda = repartir(Decimal("0.02"), percentuais)
        assert primeira == segunda
        # 0,02 x 33,33% = 0,006666 (duas vezes) e 0,02 x 33,34% = 0,006668: C e depois A (empate A/B).
        assert [p.valor for p in primeira] == [Decimal("0.01"), Decimal("0.00"), Decimal("0.01")]

    @pytest.mark.parametrize("anexo", ANEXOS)
    def test_valor_devido_nunca_passa_da_nominal(self, anexo: str) -> None:
        for faixa in faixas(anexo)[:5]:
            for rbt12 in (max(faixa.de, Decimal("0.01")), (faixa.de + faixa.ate) / 2, faixa.ate):
                previa = _previa(anexo, str(rbt12.quantize(Decimal("0.01"))), "10000.00")
                assert previa.valor_devido <= Decimal("10000.00") * faixa.aliquota_nominal / 100
                assert _soma(previa) == previa.valor_devido


class TestFontesConfiguraveis:
    """A fronteira de vigência e as invariantes da tabela são dado, não código."""

    @pytest.fixture
    def limpar_cache(self) -> Iterator[None]:
        simples_previa.vigencia.cache_clear()
        simples_previa.fontes.cache_clear()
        yield
        simples_previa.vigencia.cache_clear()
        simples_previa.fontes.cache_clear()

    def test_fronteira_vem_do_arquivo(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limpar_cache: None
    ) -> None:
        original = json.loads(simples_previa.ARQUIVO_VIGENCIA.read_text(encoding="utf-8"))
        original["fim_exclusivo"] = "2026-06-01"
        arquivo = tmp_path / "vigencia.json"
        arquivo.write_text(json.dumps(original), encoding="utf-8")
        monkeypatch.setattr(simples_previa, "ARQUIVO_VIGENCIA", arquivo)
        assert _previa_em("2026-05").valor_devido == Decimal("53.20")
        with pytest.raises(SemTabelaVigente):
            _previa_em("2026-06")

    def test_vigencia_invertida_e_fonte_corrompida(self) -> None:
        with pytest.raises(FonteCorrompida, match="vazia ou invertida"):
            montar_vigencia(
                {
                    "versao_regra": "x",
                    "inicio": "2027-01-01",
                    "fim_exclusivo": "2018-01-01",
                    "inicio_fonte": {"documento": "a"},
                    "fim_fonte": {"documento": "b"},
                }
            )

    def test_partilha_que_nao_soma_100_e_fonte_corrompida(self) -> None:
        bruto = json.loads(simples_previa.ARQUIVO_PARTILHA.read_text(encoding="utf-8"))
        bruto["anexos"]["I"]["faixas"][0]["percentuais"]["ICMS"] = "33.99"
        with pytest.raises(FonteCorrompida, match=r"somam 99\.99"):
            montar_partilha(bruto)

    def test_coluna_marcada_sem_nota_e_fonte_corrompida(self) -> None:
        bruto = json.loads(simples_previa.ARQUIVO_PARTILHA.read_text(encoding="utf-8"))
        del bruto["anexos"]["III"]["nota"]
        with pytest.raises(FonteCorrompida, match=r"\(\*\)"):
            montar_partilha(bruto)

    def test_teto_do_iss_lido_da_nota(self) -> None:
        tabela = partilhas()
        assert (tabela["III"].tributo_com_teto, tabela["III"].teto_percentual) == (
            "ISS",
            Decimal("5"),
        )
        assert (tabela["IV"].tributo_com_teto, tabela["IV"].teto_percentual) == (
            "ISS",
            Decimal("5"),
        )
        assert tabela["V"].tributo_com_teto is None
        assert tabela["I"].teto_percentual is None


def _previa_em(competencia: str) -> simples_previa.PreviaSimples:
    return calcular_previa(anexo="I", competencia=competencia, rbt12="300000", receita_mes="1000")


def _exato(anexo: str, faixa_numero: int, rbt12: Decimal, mes: Decimal) -> Fraction:
    """Oráculo do teste: valor = mes x (RBT12 x nominal - 100 x dedução) / (100 x RBT12), em fração."""
    faixa = faixas(anexo)[faixa_numero - 1]
    return (
        Fraction(mes)
        * (
            Fraction(rbt12) * Fraction(faixa.aliquota_nominal)
            - 100 * Fraction(faixa.valor_a_deduzir)
        )
        / (100 * Fraction(rbt12))
    )


def _casos_de_empate() -> list[tuple[str, int, Decimal, Decimal]]:
    """Gera, pela fórmula, pares (RBT12, mês) cujo valor exato termina em meio centavo (x,xx5).

    O mês é a RBT12 dividida por 1, 2, 4 ou 5 (quando dá centavo inteiro): assim a fração fecha em poucas
    casas e o empate aparece. Até 4 casos por faixa, nas faixas 1 a 5 dos cinco anexos.
    """
    casos: list[tuple[str, int, Decimal, Decimal]] = []
    for anexo in ANEXOS:
        for faixa in faixas(anexo)[:5]:
            achados = 0
            inicio = int(max(faixa.de, Decimal("1.00")) * 100)
            for centavos in range(inicio, inicio + 40_000, 7):
                if achados >= 4:
                    break
                rbt12 = Decimal(centavos) / 100
                for divisor in (1, 2, 4, 5):
                    if centavos % divisor:
                        continue
                    mes = Decimal(centavos // divisor) / 100
                    if (_exato(anexo, faixa.numero, rbt12, mes) * 100) % 1 == Fraction(1, 2):
                        casos.append((anexo, faixa.numero, rbt12, mes))
                        achados += 1
                        break
    return casos


class TestEmpateDeMeioCentavo:
    """A divisão intermediária (28 dígitos) arredondava a taxa para baixo e o meio centavo caía."""

    def test_caso_do_revisor(self) -> None:
        """Anexo I, RBT12 203.730, mês 101.865 (= RBT12 / 2):
        valor = (203.730 x 7,30% - 5.940) / 2 = (14.872,29 - 5.940) / 2 = 4.466,145 → 4.466,15."""
        previa = _previa("I", "203730", "101865")
        assert previa.valor_devido == Decimal("4466.15")
        assert _soma(previa) == Decimal("4466.15")

    def test_grade_gerada_pela_formula(self) -> None:
        casos = _casos_de_empate()
        assert len(casos) >= 40, len(casos)
        for anexo, numero, rbt12, mes in casos:
            exato = _exato(anexo, numero, rbt12, mes)
            esperado = Decimal(math.floor(exato * 100 + Fraction(1, 2))) / 100
            previa = _previa(anexo, str(rbt12), str(mes))
            assert previa.faixa.numero == numero
            assert previa.valor_devido == esperado, (anexo, rbt12, mes, exato)
            assert _soma(previa) == esperado


class TestEntradasQuePassavamNoModelo:
    """Valores que o modelo HTTP aceita e que estouravam depois: cada um vira erro estável."""

    @pytest.mark.parametrize("competencia", ["0000-01", "0000-12"])
    def test_ano_zero_e_competencia_invalida(self, competencia: str) -> None:
        with pytest.raises(SimplesInvalido) as erro:
            calcular_previa(anexo="I", competencia=competencia, rbt12="300000", receita_mes="1")
        assert erro.value.codigo == "SIMPLES_COMPETENCIA_INVALIDA"

    @pytest.mark.parametrize("campo", ["rbt12", "receita_mes"])
    @pytest.mark.parametrize("valor", ["1E+30", "1E+999999"])
    def test_magnitude_absurda_e_entrada_invalida(self, campo: str, valor: str) -> None:
        """`1E+999999` na receita do mês estourava `decimal.InvalidOperation` (500 na rota)."""
        entradas = {"rbt12": "300000", "receita_mes": "1000", campo: valor}
        with pytest.raises(SimplesInvalido, match="limite") as erro:
            calcular_previa(anexo="I", competencia=COMPETENCIA, **entradas)
        assert erro.value.codigo == "SIMPLES_ENTRADA_INVALIDA"

    @pytest.mark.parametrize("campo", ["rbt12", "receita_mes"])
    def test_fracao_de_centavo_e_entrada_invalida(self, campo: str) -> None:
        entradas = {"rbt12": "300000", "receita_mes": "1000", campo: "1000.001"}
        with pytest.raises(SimplesInvalido, match="centavo") as erro:
            calcular_previa(anexo="I", competencia=COMPETENCIA, **entradas)
        assert erro.value.codigo == "SIMPLES_ENTRADA_INVALIDA"

    def test_zeros_a_direita_nao_sao_fracao_de_centavo(self) -> None:
        assert _previa("I", "300000.0000", "25000.000").valor_devido == Decimal("1330.00")

    def test_no_limite_ainda_calcula(self) -> None:
        """999.999.999.999.999,99 é o maior mês aceito; 1E+15 já passa do limite técnico."""
        previa = _previa("I", "300000.00", "999999999999999.99")
        assert _soma(previa) == previa.valor_devido
        with pytest.raises(SimplesInvalido, match="limite"):
            _previa("I", "300000.00", "1E+15")
