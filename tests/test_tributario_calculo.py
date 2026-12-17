"""Cálculo de tributo: memória, Decimal e arredondamento declarado.

O que se prova, além do caminho feliz:

- **duas casas**: é o que o leiaute exige nos campos de valor;
- **modo declarado**: o resultado carrega `modo` e a fonte da decisão (ADR-009) — quem audita não precisa ler
  o código;
- **alíquota é percentual**: `18` = 18%, e a conversão acontece dentro da função. Alíquota em fração é a
  confusão que produz nota 100x errada;
- **entradas inválidas recusadas**: negativa, absurda, `NaN`, booleano, texto não numérico;
- **propriedades do arredondamento**: 0% é zero, metade arredonda para cima, dobrar alíquota dobra o valor
  dentro de um centavo, e a soma dos campos fecha com o total.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from app.tributario.calculo import (
    CENTAVO,
    MAXIMO_DECIMAIS_ALIQUOTA,
    CalculoInvalido,
    MemoriaDeCalculo,
    Tributo,
    calcular,
    somar,
)

BASE = Decimal("1000.00")


def _icms(
    base: Decimal | str | int = BASE, aliquota: Decimal | str | int = "18"
) -> MemoriaDeCalculo:
    return calcular(tributo=Tributo.ICMS, base=base, aliquota=aliquota)


class TestCaminhoFeliz:
    def test_dezoito_por_cento_de_mil(self) -> None:
        memoria = _icms()
        assert memoria.valor == Decimal("180.00")
        assert memoria.base == BASE
        assert memoria.aliquota == Decimal("18")

    def test_duas_casas_sempre(self) -> None:
        """Campo de valor na nota tem 2 decimais: `33.33`, nunca `33.3333`."""
        memoria = _icms(base="333.33", aliquota="10")
        assert memoria.valor == Decimal("33.33")
        assert memoria.valor.as_tuple().exponent == -2

    def test_memoria_carrega_as_regras(self) -> None:
        memoria = _icms()
        assert memoria.casas == 2
        assert memoria.modo == "ROUND_HALF_UP"
        assert "leiaute NF-e 4.00" in memoria.fonte_casas
        assert "ADR-009" in memoria.fonte_modo

    def test_base_mais_valor(self) -> None:
        assert _icms().base_mais_valor == Decimal("1180.00")

    @pytest.mark.parametrize("tributo", list(Tributo))
    def test_todos_os_tributos_aceitos(self, tributo: Tributo) -> None:
        memoria = calcular(tributo=tributo, base=BASE, aliquota="5")
        assert memoria.tributo is tributo
        assert memoria.valor == Decimal("50.00")

    def test_aliquota_com_quatro_casas(self) -> None:
        """1,2345% existe (PIS/COFINS monofásico tem frações)."""
        memoria = _icms(base="1234.56", aliquota="1.2345")
        assert memoria.valor == Decimal("15.24")

    def test_base_zero(self) -> None:
        assert _icms(base="0").valor == Decimal("0.00")

    def test_aliquota_zero(self) -> None:
        assert _icms(aliquota="0").valor == Decimal("0.00")


class TestArredondamento:
    def test_metade_sobe(self) -> None:
        """`ROUND_HALF_UP`: 0,005 sobe. O modo está declarado no resultado, não escondido."""
        memoria = _icms(base="1.00", aliquota="0.5")
        assert memoria.valor == Decimal("0.01")

    def test_abaixo_da_metade_desce(self) -> None:
        assert _icms(base="1.00", aliquota="0.49").valor == Decimal("0.00")

    def test_zero_por_cento_e_zero(self) -> None:
        assert _icms(base="999999.99", aliquota="0").valor == Decimal("0.00")

    def test_dobrar_aliquota_dobra_o_valor(self) -> None:
        simples = _icms(base="777.77", aliquota="7")
        dobro = _icms(base="777.77", aliquota="14")
        assert abs(dobro.valor - simples.valor * 2) <= CENTAVO

    def test_trocar_base_por_aliquota_preserva_o_produto(self) -> None:
        a = _icms(base="500.00", aliquota="18")
        b = _icms(base="1000.00", aliquota="9")
        assert a.valor == b.valor

    def test_soma_dos_campos_fecha(self) -> None:
        icms = _icms(aliquota="18")
        pis = calcular(tributo=Tributo.PIS, base=BASE, aliquota="1.65")
        cofins = calcular(tributo=Tributo.COFINS, base=BASE, aliquota="7.6")
        assert somar(icms, pis, cofins) == Decimal("272.50")

    def test_somar_uma_memoria(self) -> None:
        assert somar(_icms()) == Decimal("180.00")

    def test_somar_nada_recusa(self) -> None:
        with pytest.raises(CalculoInvalido, match="nada a somar"):
            somar()


class TestEntradasInvalidas:
    def test_base_negativa(self) -> None:
        with pytest.raises(CalculoInvalido, match="negativa"):
            _icms(base="-1")

    def test_aliquota_negativa(self) -> None:
        with pytest.raises(CalculoInvalido, match="negativa"):
            _icms(aliquota="-1")

    def test_aliquota_acima_de_cem(self) -> None:
        with pytest.raises(CalculoInvalido, match="passar de 100"):
            _icms(aliquota="101")

    def test_aliquota_de_100_por_cento_e_o_limite_aceito(self) -> None:
        assert calcular(tributo=Tributo.ICMS, base=BASE, aliquota="100").valor == BASE

    @pytest.mark.parametrize("aliquota", ["1.23456", "0.00001"])
    def test_aliquota_com_casas_demais(self, aliquota: str) -> None:
        with pytest.raises(CalculoInvalido, match=str(MAXIMO_DECIMAIS_ALIQUOTA)):
            _icms(aliquota=aliquota)

    def test_booleano_recusado(self) -> None:
        """`True` é `int` em Python: aceitar como 1 seria surpresa silenciosa."""
        with pytest.raises(CalculoInvalido, match="booleano"):
            calcular(tributo=Tributo.ICMS, base=True, aliquota="18")  # type: ignore[arg-type]

    def test_texto_nao_numerico(self) -> None:
        with pytest.raises(CalculoInvalido, match="não é número"):
            _icms(base="mil reais")

    def test_nan_recusado(self) -> None:
        with pytest.raises(CalculoInvalido, match="finito"):
            _icms(aliquota=Decimal("NaN"))

    def test_infinito_recusado(self) -> None:
        with pytest.raises(CalculoInvalido, match="finito"):
            _icms(base=Decimal("Infinity"))

    def test_tipo_inesperado(self) -> None:
        with pytest.raises(CalculoInvalido, match="Decimal, int ou str"):
            calcular(tributo=Tributo.ICMS, base=1.5, aliquota="18")  # type: ignore[arg-type]

    def test_virgula_decimal_e_aceita(self) -> None:
        """Quem digita no Brasil escreve `1.234,56` como `1234,56`; aceitar vírgula evita erro de digitação."""
        assert _icms(base="1234,56", aliquota="10").base == Decimal("1234.56")
