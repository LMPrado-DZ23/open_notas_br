"""Alíquotas de IBS/CBS: número com artigo, ou recusa declarada.

O teste que dá valor a este módulo é o **cruzamento com a lei salva**: cada alíquota é procurada no texto de
`sources/oficiais/insumos-2026-12-03/lc-214-2025.htm` junto do artigo que a fundamenta. Se alguém transcrever
errado (0,9 por 0,09) ou trocar o ano, quebra aqui — não na nota fiscal.

E o outro lado: as competências em que a lei **delega** a fixação não podem devolver número. Um "0,1% por
analogia" em 2026 seria exatamente o erro que o projeto proíbe.
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import pytest
from app.tributario.reforma import (
    ARQUIVO_DA_LEI,
    SHA256_DA_LEI,
    AliquotaNaoFixadaEmLei,
    aliquota_cbs,
    aliquota_ibs,
    ibs_por_ente,
    sha256_da_lei,
    vigente_em,
)

TEXTO = " ".join(
    re.sub(
        r"<[^>]+>", " ", Path(ARQUIVO_DA_LEI).read_text(encoding="latin-1", errors="replace")
    ).split()
)


def trecho(artigo: str, limite: int = 900) -> str:
    """Texto do artigo, para conferir o número na fonte."""
    inicio = TEXTO.find(artigo)
    assert inicio >= 0, f"artigo {artigo} não encontrado na lei salva"
    return TEXTO[inicio : inicio + limite]


class TestFonte:
    def test_lei_esta_no_repositorio(self) -> None:
        assert Path(ARQUIVO_DA_LEI).is_file()

    def test_sha256_confere(self) -> None:
        """Compara o conteúdo com fim de linha normalizado: o git pode reescrever CRLF no checkout, o byte cru não."""
        assert sha256_da_lei() == SHA256_DA_LEI


class TestCbs:
    def test_2026_e_zero_nove(self) -> None:
        aliquota = aliquota_cbs(2026)
        assert aliquota.valor == Decimal("0.9")
        assert "346" in aliquota.fundamento

    def test_numero_esta_na_lei(self) -> None:
        """0,9% precisa aparecer no artigo 346 do texto salvo — não é número de memória."""
        assert "0,9%" in trecho("Art. 346")

    @pytest.mark.parametrize("ano", [2027, 2028])
    def test_2027_2028_delega(self, ano: int) -> None:
        with pytest.raises(AliquotaNaoFixadaEmLei, match="347"):
            aliquota_cbs(ano)

    @pytest.mark.parametrize("ano", [2029, 2033, 2040])
    def test_de_2029_em_diante_delega(self, ano: int) -> None:
        with pytest.raises(AliquotaNaoFixadaEmLei, match=r"referência|referencia"):
            aliquota_cbs(ano)

    @pytest.mark.parametrize("ano", [2020, 2025])
    def test_antes_de_2026_nao_existe(self, ano: int) -> None:
        with pytest.raises(AliquotaNaoFixadaEmLei, match="não há CBS"):
            aliquota_cbs(ano)


class TestFormato:
    def test_percentual_com_simbolo(self) -> None:
        """A tela mostra `0.9%`, não `0.9` nem `0,9` — formatação é do objeto, não de cada chamador."""
        assert aliquota_cbs(2026).percentual == "0.9%"

    def test_aliquota_carrega_fonte_e_hash(self) -> None:
        aliquota = aliquota_ibs(2030)
        assert aliquota.fonte == ARQUIVO_DA_LEI
        assert aliquota.fonte_sha256 == SHA256_DA_LEI


class TestIbs:
    @pytest.mark.parametrize(
        ("ano", "valor"),
        [
            (2027, "0.10"),
            (2028, "0.10"),
            (2029, "0.30"),
            (2030, "0.60"),
            (2031, "0.90"),
            (2032, "1.20"),
        ],
    )
    def test_escalonamento_do_art_294(self, ano: int, valor: str) -> None:
        assert aliquota_ibs(ano).valor == Decimal(valor)

    @pytest.mark.parametrize(
        ("ano", "literal"),
        [
            (2027, "0,1%"),
            (2029, "0,3%"),
            (2030, "0,6%"),
            (2031, "0,9%"),
            (2032, "1,2%"),
        ],
    )
    def test_numeros_estao_no_art_294(self, ano: int, literal: str) -> None:
        assert literal in trecho("Art. 294")

    def test_2027_2028_tem_reparticao_do_art_344(self) -> None:
        assert "0,05%" in trecho("Art. 344")

    def test_2026_nao_tem_aliquota_de_ibs(self) -> None:
        """2026 é ano de teste da CBS; a lei não fixa IBS para lá."""
        with pytest.raises(AliquotaNaoFixadaEmLei, match="2026"):
            aliquota_ibs(2026)

    def test_2033_em_diante_delega(self) -> None:
        with pytest.raises(AliquotaNaoFixadaEmLei, match="lei específica"):
            aliquota_ibs(2033)

    def test_ano_fora_da_faixa(self) -> None:
        with pytest.raises(AliquotaNaoFixadaEmLei, match="2027 a 2032"):
            aliquota_ibs(2024)


class TestReparticao:
    @pytest.mark.parametrize("ano", [2027, 2028])
    def test_divide_meio_a_meio(self, ano: int) -> None:
        assert ibs_por_ente(ano) == {"estadual": Decimal("0.05"), "municipal": Decimal("0.05")}

    @pytest.mark.parametrize("ano", [2026, 2029, 2030])
    def test_fora_do_bienio_recusa(self, ano: int) -> None:
        with pytest.raises(AliquotaNaoFixadaEmLei, match="344"):
            ibs_por_ente(ano)

    def test_soma_bate_com_o_total_do_ano(self) -> None:
        partes = ibs_por_ente(2027)
        assert partes["estadual"] + partes["municipal"] == aliquota_ibs(2027).valor


class TestVigente:
    def test_2026_tem_cbs_e_nao_tem_ibs(self) -> None:
        cbs, ibs = vigente_em(2026)
        assert cbs.valor == Decimal("0.9")
        assert ibs is None

    def test_2030_tem_ibs_sem_cbs(self) -> None:
        """Cada lado é independente: em 2030 o IBS tem número e a CBS ainda depende de referência."""
        cbs, ibs = vigente_em(2030)
        assert cbs is None
        assert ibs is not None
        assert ibs.valor == Decimal("0.60")

    def test_aceita_date(self) -> None:
        from datetime import date

        cbs, _ = vigente_em(date(2026, 6, 1))
        assert cbs is not None
        assert cbs.competencia == 2026


class TestComportamentoDeRecusa:
    def test_erro_carrega_artigo_e_competencia(self) -> None:
        with pytest.raises(AliquotaNaoFixadaEmLei) as erro:
            aliquota_cbs(2027)
        assert erro.value.competencia == 2027
        assert "347" in erro.value.artigo
        assert "não estima alíquota" in str(erro.value)

    def test_erro_explica_em_texto_para_a_tela(self) -> None:
        with pytest.raises(AliquotaNaoFixadaEmLei, match="IBS"):
            aliquota_ibs(2033)
