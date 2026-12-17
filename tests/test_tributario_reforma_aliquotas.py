"""Alíquotas de IBS/CBS: número com artigo, ou recusa declarada.

O teste que dá valor a este módulo é o **cruzamento com a lei salva**: cada alíquota é procurada no texto de
`sources/oficiais/insumos-2026-12-03/lc-214-2025.htm` junto do artigo que a fundamenta. Se alguém transcrever
errado (0,9 por 0,09) ou trocar o ano, quebra aqui — não na nota fiscal.

E o outro lado: as competências em que a lei **delega** a fixação não podem devolver número. Uma alíquota
"por analogia" em 2029 seria exatamente o erro que o projeto proíbe.
"""

from __future__ import annotations

import re
from dataclasses import FrozenInstanceError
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
        aliquota = aliquota_ibs(2027)
        assert aliquota.fonte == ARQUIVO_DA_LEI
        assert aliquota.fonte_sha256 == SHA256_DA_LEI


class TestIbs:
    """IBS: art. 343 (2026) e art. 344 (2027-2028); depois, resolução do Senado (art. 18, §8º, II).

    Correção do lote E11 (2026-12-13): a versão anterior dizia que 2026 não tinha IBS e escalonava 2029-2032
    pelo art. 294, III, que é do TEF (futebol). Os testes abaixo leem os dois artigos no texto salvo.
    """

    @pytest.mark.parametrize(
        ("ano", "estadual", "municipal"),
        [(2026, "0.1", "0"), (2027, "0.05", "0.05"), (2028, "0.05", "0.05")],
    )
    def test_aliquota_por_ente(self, ano: int, estadual: str, municipal: str) -> None:
        assert ibs_por_ente(ano) == {"estadual": Decimal(estadual), "municipal": Decimal(municipal)}
        assert aliquota_ibs(ano).valor == Decimal(estadual) + Decimal(municipal)

    def test_2026_esta_no_art_343(self) -> None:
        texto = trecho("Art. 343")
        assert "o IBS será cobrado mediante aplicação da alíquota estadual de 0,1%" in texto
        assert "343" in aliquota_ibs(2026).fundamento

    def test_2027_2028_estao_no_art_344(self) -> None:
        texto = trecho("Art. 344")
        assert "alíquota estadual de 0,05%" in texto and "alíquota municipal de 0,05%" in texto
        assert "344" in aliquota_ibs(2027).fundamento

    def test_art_294_e_do_tef_e_nao_do_ibs_geral(self) -> None:
        """O escalonamento 0,3% a 1,2% do art. 294, III, é do Regime de Tributação Específica do Futebol."""
        assert "as alíquotas dos tributos que compõem o TEF" in trecho("Art. 294")
        assert "Regime de Tributação Específica do Futebol" in trecho("Art. 293")

    @pytest.mark.parametrize("ano", [2029, 2030, 2032, 2033])
    def test_de_2029_em_diante_delega_ao_senado(self, ano: int) -> None:
        with pytest.raises(AliquotaNaoFixadaEmLei, match="Senado"):
            aliquota_ibs(ano)
        with pytest.raises(AliquotaNaoFixadaEmLei, match="361"):
            ibs_por_ente(ano)

    def test_referencia_do_ibs_e_do_senado_no_art_18(self) -> None:
        assert "para o IBS, de 2029 a 2035, nos termos dos arts. 361 a 366 e 369" in TEXTO

    def test_antes_de_2026_nao_existe(self) -> None:
        with pytest.raises(AliquotaNaoFixadaEmLei, match="não há IBS"):
            aliquota_ibs(2025)


class TestVigente:
    def test_2026_tem_cbs_e_ibs(self) -> None:
        cbs, ibs = vigente_em(2026)
        assert cbs is not None and cbs.valor == Decimal("0.9")
        assert ibs is not None and ibs.valor == Decimal("0.1")

    def test_2027_tem_ibs_sem_cbs(self) -> None:
        """Cada lado é independente: em 2027 o IBS tem número (art. 344) e a CBS depende de referência."""
        cbs, ibs = vigente_em(2027)
        assert cbs is None
        assert ibs is not None
        assert ibs.valor == Decimal("0.10")

    def test_2030_nao_tem_nenhum(self) -> None:
        assert vigente_em(2030) == (None, None)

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


class TestFronteiraDaDelegacao:
    """Antes de 2026 o tributo não existe; depois, a lei delega. O motivo da recusa não pode trocar de lado."""

    @pytest.mark.parametrize("consulta", [aliquota_cbs, ibs_por_ente])
    def test_2025_nao_tem_o_tributo(self, consulta) -> None:
        with pytest.raises(AliquotaNaoFixadaEmLei, match="antes disso não há"):
            consulta(2025)

    @pytest.mark.parametrize(
        ("consulta", "ano"), [(aliquota_cbs, 2027), (aliquota_cbs, 2029), (ibs_por_ente, 2029)]
    )
    def test_depois_de_2026_a_lei_delega(self, consulta, ano: int) -> None:
        with pytest.raises(AliquotaNaoFixadaEmLei, match=r"art\. (18|347)"):
            consulta(ano)


def test_aliquota_da_lei_nao_muda_depois_de_lida() -> None:
    """O objeto circula pelo cálculo e pela auditoria com o fundamento junto: ninguém troca o número no caminho."""
    with pytest.raises(FrozenInstanceError):
        aliquota_cbs(2026).valor = Decimal("0")  # type: ignore[misc]
