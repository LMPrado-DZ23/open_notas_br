"""Simples Nacional: fórmula do art. 18 §1º-A sobre as faixas oficiais.

O que se prova:

- a **fórmula** está certa, com a alíquota nominal tratada como percentual: Anexo I, faixa 2, RBT12
  300.000, nominal 7,30%, dedução 5.940 → (300.000 x 7,30% - 5.940) / 300.000 = 15.960 / 300.000 = **5,32%**.
  A versão anterior devolvia 7,2802% (multiplicava a RBT12 pelo percentual cru e subtraía reais);
- **continuidade nas faixas 1 a 5**: no último real de uma faixa e no primeiro centavo da seguinte a
  alíquota efetiva é a mesma (com 4 casas) — é o que o valor a deduzir foi desenhado para garantir;
- **a 6ª faixa não é contínua**, nos cinco anexos: a efetiva cai ao entrar nela. É o texto legal, não erro;
- **as faixas cobrem do zero ao teto sem buraco**;
- acima do teto é `ExcedeTeto`, com código estável e a fonte que falta — o excesso **não** foi implementado;
- RBT12 zero é recusada (divisão por zero), não vira 0%;
- `valor_devido` aplica a fração exata sobre a receita do mês e arredonda uma vez, no centavo.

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
    NaoSuportado,
    SemTabelaVigente,
    SimplesInvalido,
    aliquota_efetiva,
    anexos,
    faixa_de,
    faixas,
    valor_devido,
)

UM_CENTAVO = Decimal("0.01")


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
                assert anterior.ate + UM_CENTAVO == seguinte.de

    def test_aliquota_nominal_cresce(self) -> None:
        for anexo in ANEXOS:
            nominais = [faixa.aliquota_nominal for faixa in faixas(anexo)]
            assert nominais == sorted(nominais)

    def test_texto_original_da_celula_vem_junto(self) -> None:
        assert faixas("I")[1].texto_original == (
            "2a Faixa",
            "De 180.000,01 a 360.000,00",
            "7,30%",
            "5.940,00",
        )

    def test_anexo_inexistente_tem_codigo_estavel(self) -> None:
        with pytest.raises(SimplesInvalido, match="anexo inexistente") as erro:
            faixas("VI")
        assert erro.value.codigo == "SIMPLES_ANEXO_INEXISTENTE"


class TestFormula:
    def test_faixa_2_do_anexo_i(self) -> None:
        """(300.000 x 7,30 / 100 - 5.940) / 300.000 x 100 = (21.900 - 5.940) / 300.000 x 100 = 5,32%."""
        resultado = aliquota_efetiva("I", "300000.00")
        assert resultado.faixa == 2
        assert resultado.aliquota_nominal == Decimal("7.30")
        assert resultado.valor_a_deduzir == Decimal("5940.00")
        assert resultado.aliquota_efetiva == Decimal("5.3200")

    def test_faixa_1_do_anexo_i_e_a_nominal(self) -> None:
        """Na 1ª faixa a dedução é zero, então a efetiva é a nominal."""
        resultado = aliquota_efetiva("I", "100000.00")
        assert resultado.faixa == 1
        assert resultado.aliquota_efetiva == Decimal("4.0000")

    def test_faixa_5_do_anexo_iii_no_teto_da_faixa(self) -> None:
        """(3.600.000 x 21% - 125.640) / 3.600.000 = 630.360 / 3.600.000 = 17,51%."""
        assert aliquota_efetiva("III", "3600000.00").aliquota_efetiva == Decimal("17.5100")

    def test_formula_e_fonte_declaradas(self) -> None:
        resultado = aliquota_efetiva("I", "300000.00")
        assert "art. 18" in resultado.fonte
        assert "/ 100" in resultado.formula

    @pytest.mark.parametrize("anexo", ANEXOS)
    def test_continuidade_das_faixas_1_a_5(self, anexo: str) -> None:
        """No teto de uma faixa e no primeiro centavo da seguinte a efetiva (4 casas) é a mesma."""
        tabela = faixas(anexo)
        for anterior, seguinte in itertools.pairwise(tabela[:5]):
            no_teto = aliquota_efetiva(anexo, anterior.ate).aliquota_efetiva
            depois = aliquota_efetiva(anexo, seguinte.de).aliquota_efetiva
            assert no_teto == depois, (anexo, anterior.numero)

    @pytest.mark.parametrize("anexo", ANEXOS)
    def test_sexta_faixa_nao_e_continua(self, anexo: str) -> None:
        """A efetiva cai ao entrar na 6ª faixa (Anexo I: 11,875% → 8,5%). É a lei; não se corrige."""
        tabela = faixas(anexo)
        no_teto_da_quinta = aliquota_efetiva(anexo, tabela[4].ate).aliquota_efetiva
        inicio_da_sexta = aliquota_efetiva(anexo, tabela[5].de).aliquota_efetiva
        assert inicio_da_sexta < no_teto_da_quinta

    @pytest.mark.parametrize("anexo", ANEXOS)
    def test_efetiva_cresce_e_nao_passa_da_nominal(self, anexo: str) -> None:
        """Propriedade das faixas 1 a 5: efetiva não decresce com a RBT12 e nunca passa da nominal."""
        anterior = Decimal("0")
        for faixa in faixas(anexo)[:5]:
            passo = (faixa.ate - faixa.de) / 7
            for indice in range(8):
                receita = max(faixa.de, UM_CENTAVO) + passo * indice if indice < 7 else faixa.ate
                efetiva = aliquota_efetiva(anexo, receita.quantize(UM_CENTAVO)).aliquota_efetiva
                assert efetiva >= anterior
                assert efetiva <= faixa.aliquota_nominal
                anterior = efetiva

    def test_rbt12_com_virgula(self) -> None:
        assert aliquota_efetiva("I", "300000,00").rbt12 == Decimal("300000.00")

    def test_rbt12_negativa(self) -> None:
        with pytest.raises(SimplesInvalido, match="negativa"):
            aliquota_efetiva("I", "-1")

    def test_rbt12_zero(self) -> None:
        with pytest.raises(SimplesInvalido, match="indefinida"):
            aliquota_efetiva("I", "0")

    def test_rbt12_texto(self) -> None:
        with pytest.raises(SimplesInvalido, match=r"não é número") as erro:
            aliquota_efetiva("I", "trezentos mil")
        assert erro.value.codigo == "SIMPLES_ENTRADA_INVALIDA"

    def test_rbt12_booleano(self) -> None:
        with pytest.raises(SimplesInvalido, match="booleano"):
            aliquota_efetiva("I", True)  # type: ignore[arg-type]

    def test_rbt12_nan(self) -> None:
        with pytest.raises(SimplesInvalido, match="finito"):
            aliquota_efetiva("I", Decimal("NaN"))

    def test_rbt12_float_e_recusado(self) -> None:
        with pytest.raises(SimplesInvalido, match="Decimal, int ou str"):
            aliquota_efetiva("I", 1.5)  # type: ignore[arg-type]

    def test_rbt12_inteiro(self) -> None:
        assert aliquota_efetiva("I", 300000).aliquota_efetiva == Decimal("5.3200")


class TestTeto:
    def test_acima_do_teto_recusa_com_razao_e_codigo(self) -> None:
        with pytest.raises(ExcedeTeto, match=r"art\. 18") as erro:
            aliquota_efetiva("I", "4800000.01")
        assert isinstance(erro.value, NaoSuportado)
        assert erro.value.codigo == "SIMPLES_ACIMA_DO_TETO"
        assert erro.value.fonte_faltante is not None
        assert "excesso" in erro.value.fonte_faltante
        assert str(erro.value).startswith("não suportado")

    def test_exatamente_no_teto_e_aceito(self) -> None:
        resultado = aliquota_efetiva("I", "4800000.00")
        assert resultado.faixa == 6

    def test_faixa_de_no_teto(self) -> None:
        assert faixa_de("I", "4800000.00").numero == 6

    def test_tabela_vazia_e_recusa_e_nao_cai_na_da_lc_123(self) -> None:
        """Tupla vazia é dado de vigência sem faixas: recusa com código, nunca a tabela da LC 123 calada."""
        with pytest.raises(SemTabelaVigente) as erro:
            faixa_de("I", "300000.00", ())
        assert erro.value.codigo == "SIMPLES_TABELA_VAZIA"
        assert erro.value.fonte_faltante


class TestValorDevido:
    def test_mes_dentro_da_faixa(self) -> None:
        """25.000,00 x 5,32% = 1.330,00."""
        assert valor_devido("I", "300000.00", "25000.00") == Decimal("1330.00")

    def test_anexo_iii_faixa_2(self) -> None:
        """Anexo III, 300.000: (300.000 x 11,20% - 9.360) / 300.000 = 24.240 / 300.000 = 8,08%.
        25.000 x 8,08% = 2.020,00."""
        assert valor_devido("III", "300000.00", "25000.00") == Decimal("2020.00")

    def test_sem_arredondar_a_aliquota_antes(self) -> None:
        """Anexo IV, RBT12 1.900.000: efetiva = 234.220 / 1.900.000 = 12,3273684210...%.
        50.000 x 12,3273684210...% = 6.163,684...  → 6.163,68. Com a efetiva exibida (12,3274%) daria
        6.163,70: dois centavos de diferença, por isso o valor usa a fração exata."""
        assert valor_devido("IV", "1900000.00", "50000.00") == Decimal("6163.68")
        assert aliquota_efetiva("IV", "1900000.00").aliquota_efetiva == Decimal("12.3274")

    def test_receita_do_mes_zero(self) -> None:
        assert valor_devido("I", "300000.00", "0") == Decimal("0.00")

    def test_receita_do_mes_negativa(self) -> None:
        with pytest.raises(SimplesInvalido, match="negativa"):
            valor_devido("I", "300000.00", "-1")
