"""Busca nas tabelas fiscais: normalização, limite e relevância.

Os casos aqui são os que faltavam para a busca ser previsível para quem digita no ERP: acento, caixa,
código com pontuação, limite fora da faixa e termo vazio.
"""

from __future__ import annotations

import pytest
from app.tax import cest, nbs, ncm
from app.tax.busca import (
    LIMITE_MAXIMO,
    normalizar_limite,
    posicao_na_descricao,
    ranquear,
    sem_acento,
)


class TestNormalizacao:
    def test_sem_acento_e_minusculo(self) -> None:
        assert sem_acento("Serviços de Construção") == "servicos de construcao"
        assert sem_acento("  CERVEJAS  ") == "cervejas"

    def test_limite_none_usa_padrao(self) -> None:
        assert normalizar_limite(None) == 20

    def test_limite_e_preso_na_faixa(self) -> None:
        assert normalizar_limite(0) == 1
        assert normalizar_limite(-5) == 1
        assert normalizar_limite(10_000) == LIMITE_MAXIMO


class TestRanquear:
    def test_termo_vazio_nao_casa(self) -> None:
        assert ranquear("22030000", "Cervejas de malte", "") is None

    def test_codigo_exato_vem_antes_de_prefixo(self) -> None:
        assert ranquear("2203", "", "2203") == 0
        assert ranquear("22030000", "", "2203") == 1
        assert ranquear("22030001", "", "22030000") is None, (
            "código diferente não é prefixo do outro"
        )

    def test_trecho_no_codigo(self) -> None:
        assert ranquear("122030000", "", "22030000") == 2

    def test_descricao_sem_acento(self) -> None:
        assert ranquear("99999999", "Cervejas de malte", "cerveja") == 3

    def test_sem_correspondencia(self) -> None:
        assert ranquear("11111111", "Outra coisa", "cerveja") is None

    def test_posicao_na_descricao(self) -> None:
        assert posicao_na_descricao("Cervejas de malte", "cerveja") == 0
        assert posicao_na_descricao("Outra coisa", "cerveja") == 10_000


class TestBuscaVazia:
    @pytest.mark.parametrize("modulo", (ncm, nbs, cest))
    def test_termo_vazio_devolve_tupla_vazia(self, modulo: object) -> None:
        assert modulo.buscar_texto("") == ()  # type: ignore[attr-defined]


class TestBuscaReal:
    def test_ncm_por_descricao_sem_acento(self) -> None:
        itens = ncm.buscar_texto("cerveja", limite=5)
        assert itens
        assert itens[0].codigo == "22030000"

    def test_ncm_por_codigo(self) -> None:
        assert ncm.buscar_texto("01012100")[0].codigo == "01012100"

    def test_nbs_por_descricao(self) -> None:
        itens = nbs.buscar_texto("construcao", limite=3)
        assert itens
        assert any("constru" in item.descricao.casefold() for item in itens)

    def test_cest_nao_devolve_revogado(self) -> None:
        itens = cest.buscar_texto("revogado", limite=50)
        assert all(item.revogado is False for item in itens)

    def test_cest_por_ncm_vinculado(self) -> None:
        itens = cest.buscar_texto("38151210", limite=5)
        assert any(item.cest == "0100100" for item in itens)
