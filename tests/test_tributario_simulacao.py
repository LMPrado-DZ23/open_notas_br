"""Simulação de cálculo: prévia item a item com memória, antes de emitir.

O que se prova:

- **alíquota vem do chamador** e é ela que aparece na memória — o motor não escolhe taxa;
- **item** = quantidade x valor unitário, arredondado em 2 casas, e o **total é a soma dos itens** (não o
  cálculo sobre a soma das bases), como na nota real;
- **base informada** substitui o total do item (é o caso de desconto/frete);
- **propriedades**: dobrar a quantidade dobra o total; tributo de 0% é zero; a soma dos tributos por item fecha
  com o total de tributos;
- **recusas**: lista vazia, mais de 990 itens, quantidade zero/negativa, valor negativo, sem tributo, número
  inválido e `NaN`;
- **o escrito é o mesmo da emissão**: a prévia usa `calculo.calcular`, então não há dois arredondamentos.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from app.core.catalogo_erros import ErroDeCliente
from app.tributario.calculo import Tributo
from app.tributario.simulacao import MAXIMO_ITENS, RegraTributo, simular

ITENS = [
    {"descricao": "Produto A", "quantidade": "2", "valor_unitario": "100.00"},
    {"quantidade": "1", "valor_unitario": "50.50"},
]
REGRAS = [
    RegraTributo(Tributo.ICMS, Decimal("18")),
    RegraTributo(Tributo.PIS, Decimal("1.65")),
]


class TestCalculo:
    def test_total_do_documento(self) -> None:
        resultado = simular(itens=ITENS, regras=REGRAS)
        assert resultado.valor_produtos == Decimal("250.50")
        assert resultado.total_tributos == Decimal("49.22")
        assert resultado.total_documento == Decimal("299.72")

    def test_memoria_por_item(self) -> None:
        resultado = simular(itens=ITENS, regras=REGRAS)
        primeiro = resultado.itens[0]
        assert primeiro.valor_total == Decimal("200.00")
        assert [memoria.valor for memoria in primeiro.tributos] == [
            Decimal("36.00"),
            Decimal("3.30"),
        ]
        assert primeiro.tributos[0].tributo is Tributo.ICMS
        assert primeiro.tributos[0].aliquota == Decimal("18")

    def test_item_sem_descricao(self) -> None:
        resultado = simular(itens=ITENS, regras=REGRAS)
        assert resultado.itens[0].descricao == "Produto A"
        assert resultado.itens[1].descricao is None

    def test_base_informada_substitui_o_total(self) -> None:
        """Desconto ou frete mudam a base sem mudar a quantidade."""
        resultado = simular(
            itens=[{"quantidade": "1", "valor_unitario": "100.00", "base": "80.00"}],
            regras=[RegraTributo(Tributo.ICMS, Decimal("18"))],
        )
        assert resultado.itens[0].valor_total == Decimal("100.00")
        assert resultado.itens[0].base == Decimal("80.00")
        assert resultado.itens[0].tributos[0].valor == Decimal("14.40")

    def test_arredondamento_do_item(self) -> None:
        """3 x 33,333 = 99,999 → 100,00 no item, como o campo de valor da nota."""
        resultado = simular(
            itens=[{"quantidade": "3", "valor_unitario": "33.333"}],
            regras=[RegraTributo(Tributo.ICMS, Decimal("0"))],
        )
        assert resultado.itens[0].valor_total == Decimal("100.00")

    def test_memoria_do_criterio(self) -> None:
        memoria = simular(itens=ITENS, regras=REGRAS).memoria
        assert memoria["modo"] == "ROUND_HALF_UP"
        assert "ADR-009" in memoria["arredondamento"]

    @pytest.mark.parametrize("tributo", list(Tributo))
    def test_todos_os_tributos(self, tributo: Tributo) -> None:
        resultado = simular(
            itens=[{"quantidade": "1", "valor_unitario": "100.00"}],
            regras=[RegraTributo(tributo, Decimal("10"))],
        )
        assert resultado.total_tributos == Decimal("10.00")


class TestPropriedades:
    def test_dobrar_quantidade_dobra_o_total(self) -> None:
        simples = simular(
            itens=[{"quantidade": "1", "valor_unitario": "99.99"}],
            regras=[RegraTributo(Tributo.ICMS, Decimal("18"))],
        )
        dobro = simular(
            itens=[{"quantidade": "2", "valor_unitario": "99.99"}],
            regras=[RegraTributo(Tributo.ICMS, Decimal("18"))],
        )
        assert abs(dobro.total_documento - simples.total_documento * 2) <= Decimal("0.02")

    def test_soma_dos_itens_fecha_com_o_total(self) -> None:
        resultado = simular(itens=ITENS * 3, regras=REGRAS)
        soma_itens = sum(item.valor_total for item in resultado.itens)
        assert soma_itens == resultado.valor_produtos

    def test_soma_dos_tributos_fecha(self) -> None:
        resultado = simular(itens=ITENS, regras=REGRAS)
        soma = sum(item.total_tributos for item in resultado.itens)
        assert soma == resultado.total_tributos

    def test_aliquota_zero_nao_gera_tributo(self) -> None:
        resultado = simular(
            itens=ITENS,
            regras=[RegraTributo(Tributo.ICMS, Decimal("0"))],
        )
        assert resultado.total_tributos == Decimal("0.00")
        assert resultado.total_documento == resultado.valor_produtos


class TestRecusas:
    def test_sem_itens(self) -> None:
        with pytest.raises(ErroDeCliente, match="ao menos um item"):
            simular(itens=[], regras=REGRAS)

    def test_itens_demais(self) -> None:
        with pytest.raises(ErroDeCliente, match=str(MAXIMO_ITENS)):
            simular(
                itens=[{"quantidade": "1", "valor_unitario": "1.00"}] * (MAXIMO_ITENS + 1),
                regras=REGRAS,
            )

    def test_sem_tributo(self) -> None:
        """Sem alíquota a prévia mentiria por omissão: o motor não define alíquota."""
        with pytest.raises(ErroDeCliente, match="não define alíquota"):
            simular(itens=ITENS, regras=[])

    @pytest.mark.parametrize("quantidade", ["0", "-1"])
    def test_quantidade_invalida(self, quantidade: str) -> None:
        with pytest.raises(ErroDeCliente, match="maior que zero"):
            simular(itens=[{"quantidade": quantidade, "valor_unitario": "10.00"}], regras=REGRAS)

    def test_valor_unitario_negativo(self) -> None:
        with pytest.raises(ErroDeCliente, match="negativo"):
            simular(itens=[{"quantidade": "1", "valor_unitario": "-1"}], regras=REGRAS)

    def test_base_negativa(self) -> None:
        with pytest.raises(ErroDeCliente, match="base do item"):
            simular(
                itens=[{"quantidade": "1", "valor_unitario": "10.00", "base": "-1"}], regras=REGRAS
            )

    def test_texto_no_lugar_de_numero(self) -> None:
        with pytest.raises(ErroDeCliente, match="não é número"):
            simular(itens=[{"quantidade": "dois", "valor_unitario": "10.00"}], regras=REGRAS)

    def test_tipo_inesperado(self) -> None:
        with pytest.raises(ErroDeCliente, match="precisa ser número"):
            simular(itens=[{"quantidade": 1.5, "valor_unitario": "10.00"}], regras=REGRAS)

    def test_nan(self) -> None:
        with pytest.raises(ErroDeCliente, match="finito"):
            simular(itens=[{"quantidade": "NaN", "valor_unitario": "10.00"}], regras=REGRAS)

    def test_aceita_decimal_e_int(self) -> None:
        """Decimal e inteiro entram sem conversão de texto: o chamador pode mandar número de verdade."""
        resultado = simular(
            itens=[{"quantidade": 2, "valor_unitario": Decimal("10.00")}],
            regras=[RegraTributo(Tributo.ICMS, Decimal("10"))],
        )
        assert resultado.valor_produtos == Decimal("20.00")

    def test_falta_quantidade(self) -> None:
        with pytest.raises(ErroDeCliente, match="falta"):
            simular(itens=[{"valor_unitario": "10.00"}], regras=REGRAS)

    def test_aliquota_invalida_vem_do_calculo(self) -> None:
        with pytest.raises(ErroDeCliente, match="item 1"):
            simular(
                itens=[{"quantidade": "1", "valor_unitario": "10.00"}],
                regras=[RegraTributo(Tributo.ICMS, Decimal("150"))],
            )
