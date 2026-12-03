"""Simples Nacional: fórmula do art. 18 §1º-A sobre as faixas oficiais.

O que se prova:

- a **fórmula** está certa: faixa 2 do Anexo I, RBT12 300.000, alíquota 7,30%, dedução 5.940 → 7,2802%;
- **toda faixa** devolve a alíquota efetiva maior que a nominal da faixa anterior e menor que a nominal da
  própria faixa (é a propriedade que o desenho da LC 123 garante);
- **as faixas cobrem do zero ao teto sem buraco** (o JSON já valida continuidade; aqui provamos o uso);
- acima do teto é `ExcedeTeto`, com a razão escrita — o tratamento do excesso **não** foi implementado;
- RBT12 zero é recusada (divisão por zero), não vira 0%;
- `valor_devido` aplica a alíquota efetiva sobre a receita do mês, com 2 casas.

Não se prova: que a empresa pode optar pelo Simples, nem a escolha do anexo. Isso depende de fatos que o
sistema não conhece.
"""

from __future__ import annotations

import itertools
from decimal import Decimal

import pytest
from app.tributario.simples import (
    ANEXOS,
    ExcedeTeto,
    SimplesInvalido,
    aliquota_efetiva,
    anexos,
    faixa_de,
    faixas,
    valor_devido,
)


class TestFaixas:
    def test_cinco_anexos(self) -> None:
        assert anexos() == ANEXOS
        assert len(anexos()) == 5

    def test_seis_faixas_por_anexo(self) -> None:
        for anexo in ANEXOS:
            assert len(faixas(anexo)) == 6

    def test_teto_de_cada_anexo(self) -> None:
        """Todas as 6ª faixas terminam em 4.800.000,00: é o teto do Simples."""
        for anexo in ANEXOS:
            assert faixas(anexo)[-1].ate == Decimal("4800000.00")

    def test_primeira_faixa_comeca_em_zero(self) -> None:
        for anexo in ANEXOS:
            assert faixas(anexo)[0].de == Decimal("0.00")

    def test_faixas_sem_buraco(self) -> None:
        """Fim de uma faixa + 0,01 é o começo da seguinte: receita não cai em terra de ninguém."""
        for anexo in ANEXOS:
            tabela = faixas(anexo)
            for anterior, seguinte in itertools.pairwise(tabela):
                assert anterior.ate + Decimal("0.01") == seguinte.de

    def test_aliquota_nominal_cresce(self) -> None:
        for anexo in ANEXOS:
            nominais = [faixa.aliquota_nominal for faixa in faixas(anexo)]
            assert nominais == sorted(nominais)

    def test_anexo_inexistente(self) -> None:
        with pytest.raises(SimplesInvalido, match="anexo inexistente"):
            faixas("VI")


class TestFormula:
    def test_faixa_2_do_anexo_i(self) -> None:
        """Caso conferível na mão: (300.000 x 7,30% - 5.940) / 300.000 = 7,2802%."""
        resultado = aliquota_efetiva("I", "300000.00")
        assert resultado.faixa == 2
        assert resultado.aliquota_nominal == Decimal("7.30")
        assert resultado.valor_a_deduzir == Decimal("5940.00")
        assert resultado.aliquota_efetiva == Decimal("7.2802")

    def test_faixa_1_do_anexo_i_e_a_nominal(self) -> None:
        """Na 1ª faixa a dedução é zero, então a efetiva é a nominal."""
        resultado = aliquota_efetiva("I", "100000.00")
        assert resultado.faixa == 1
        assert resultado.aliquota_efetiva == Decimal("4.0000")

    def test_formula_e_fonte_declaradas(self) -> None:
        resultado = aliquota_efetiva("I", "300000.00")
        assert "art. 18" in resultado.fonte
        assert "RBT12" in resultado.formula

    @pytest.mark.parametrize("anexo", ANEXOS)
    def test_efetiva_entre_nominal_anterior_e_propria(self, anexo: str) -> None:
        """Propriedade do desenho legal: a efetiva fica entre a nominal da faixa anterior e a da faixa atual."""
        tabela = faixas(anexo)
        for faixa in tabela[1:]:
            meio = (faixa.de + faixa.ate) / 2
            efetiva = aliquota_efetiva(anexo, meio).aliquota_efetiva
            anterior = tabela[faixa.numero - 2].aliquota_nominal
            assert anterior <= efetiva <= faixa.aliquota_nominal + Decimal("0.0001")

    def test_rbt12_com_virgula(self) -> None:
        assert aliquota_efetiva("I", "300000,00").rbt12 == Decimal("300000.00")

    def test_rbt12_negativa(self) -> None:
        with pytest.raises(SimplesInvalido, match="negativa"):
            aliquota_efetiva("I", "-1")

    def test_rbt12_zero(self) -> None:
        with pytest.raises(SimplesInvalido, match="indefinida"):
            aliquota_efetiva("I", "0")

    def test_rbt12_texto(self) -> None:
        with pytest.raises(SimplesInvalido, match=r"não é número"):
            aliquota_efetiva("I", "trezentos mil")

    def test_rbt12_booleano(self) -> None:
        with pytest.raises(SimplesInvalido, match="booleano"):
            aliquota_efetiva("I", True)  # type: ignore[arg-type]

    def test_rbt12_nan(self) -> None:
        with pytest.raises(SimplesInvalido, match="finito"):
            aliquota_efetiva("I", Decimal("NaN"))


class TestTeto:
    def test_acima_do_teto_recusa_com_razao(self) -> None:
        with pytest.raises(ExcedeTeto, match=r"art\. 18"):
            aliquota_efetiva("I", "4800000.01")

    def test_exatamente_no_teto_e_aceito(self) -> None:
        resultado = aliquota_efetiva("I", "4800000.00")
        assert resultado.faixa == 6

    def test_faixa_de_no_teto(self) -> None:
        assert faixa_de("I", "4800000.00").numero == 6


class TestValorDevido:
    def test_mes_dentro_da_faixa(self) -> None:
        """25.000,00 x 7,2802% = 1.820,05."""
        assert valor_devido("I", "300000.00", "25000.00") == Decimal("1820.05")

    def test_receita_do_mes_zero(self) -> None:
        assert valor_devido("I", "300000.00", "0") == Decimal("0.00")

    def test_receita_do_mes_negativa(self) -> None:
        with pytest.raises(SimplesInvalido, match="negativa"):
            valor_devido("I", "300000.00", "-1")

    def test_anexo_diferente_muda_o_valor(self) -> None:
        anexo_i = valor_devido("I", "300000.00", "25000.00")
        anexo_iii = valor_devido("III", "300000.00", "25000.00")
        assert anexo_i != anexo_iii

    def test_rbt12_tipo_inesperado(self) -> None:
        with pytest.raises(SimplesInvalido, match="Decimal, int ou str"):
            aliquota_efetiva("I", 1.5)  # type: ignore[arg-type]
