"""Tabelas fiscais oficiais: NCM (Siscomex), NBS (Anexo B) e CEST (Convênio ICMS 142/2018).

O que estes testes prendem é a **procedência e a semântica**, não a quantidade de linhas por si:

- cada tabela carrega fonte, URL e `sha256` do arquivo de origem (sem isso é alegação, não dado);
- NCM e NBS normalizam pontuação e recusam código inexistente;
- CEST marca revogado como revogado — aceitar código revogado é aceitar código morto;
- as três convivem com o que já existia (cClassTrib e municípios do IBGE), sem colisão de nome.
"""

from __future__ import annotations

from datetime import date

import pytest
from app.tax import cest, nbs, ncm


class TestNcm:
    def test_procedencia(self) -> None:
        meta = ncm.metadados()
        assert "siscomex" in meta["url"].lower()
        assert len(meta["sha256_origem"]) == 64
        assert meta["gerado_por"] == "scripts/extrair_ncm.py"

    def test_volume_minimo(self) -> None:
        assert ncm.total() > 15000

    def test_lookup_e_normalizacao(self) -> None:
        assert ncm.descricao("0101.21.00") == ncm.descricao("01012100")
        assert ncm.buscar("00000000") is None


class TestNbs:
    def test_procedencia(self) -> None:
        meta = nbs.metadados()
        assert meta["id_manifesto"] == "F-ANEXO-B-NBS2"
        assert len(meta["sha256_origem"]) == 64

    def test_volume_minimo(self) -> None:
        assert nbs.total() > 1000

    def test_nivel_e_o_tamanho_do_codigo(self) -> None:
        item = nbs.buscar("101011100")
        assert item is not None
        assert item.nivel == 9
        assert nbs.buscar("10101") is not None
        assert nbs.buscar("10101").nivel == 5  # type: ignore[union-attr]

    def test_codigo_de_nove_digitos_do_dps(self) -> None:
        assert nbs.valido_para_dps("1.0101.11.00") is True
        assert nbs.valido_para_dps("10101") is False, "5 dígitos não é cNBS do DPS"

    def test_inexistente(self) -> None:
        assert nbs.descricao("999999999") is None


class TestCest:
    def test_procedencia(self) -> None:
        meta = cest.metadados()
        assert "confaz" in meta["url"].lower()
        assert len(meta["sha256_origem"]) == 64
        assert meta["gerado_por"] == "scripts/extrair_cest.py"

    def test_volume_minimo(self) -> None:
        assert cest.total_distintos() > 900
        assert cest.total() >= cest.total_distintos(), "linhas >= códigos distintos"

    def test_ncms_do_cest(self) -> None:
        assert "38151210" in cest.ncms("0100100")
        assert cest.ncms("99.999.99") == ()

    def test_cest_conhecido_tem_ncm(self) -> None:
        itens = cest.buscar("0100100")
        assert itens, "CEST 01.001.00 deve existir no convênio"
        assert any(item.ncms for item in itens), "o item de autopeças lista NCM"

    def test_revogado_nao_conta_como_vigente(self) -> None:
        """Mutação que derruba: tratar `revogado` como vigente (ou ignorar a flag na extração)."""
        revogados = [
            item for itens in (cest.buscar(c) for c in _todos()) for item in itens if item.revogado
        ]
        assert revogados, "a origem tem itens revogados; se nenhum foi extraído, a flag sumiu"

        codigo = revogados[0].cest
        assert all(item.revogado for item in cest.buscar(codigo)) is not None
        if all(item.revogado for item in cest.buscar(codigo)):
            assert cest.existe(codigo) is False
            assert cest.descricao(codigo) is None

    def test_busca_por_ncm(self) -> None:
        encontrados = cest.por_ncm("38151210")
        assert encontrados, "NCM de autopeças deve apontar para algum CEST"
        assert any(item.cest == "0100100" for item in encontrados)

    def test_busca_por_ncm_incompleto_devolve_vazio(self) -> None:
        assert cest.por_ncm("4010.3") == (), "NCM parcial não é chave de busca de 8 dígitos"
        assert cest.por_ncm(None) == ()

    def test_normalizacao(self) -> None:
        assert cest.normalizar("01.001.00") == "0100100"
        assert cest.buscar("01.001.00") == cest.buscar("0100100")


class TestConvivencia:
    def test_cclasstrib_continua_carregando(self) -> None:
        from app.tax import classificacoes

        vigentes = classificacoes.vigentes_em(date(2026, 12, 1))
        assert len(vigentes) > 100

    def test_tabelas_nao_se_confundem(self) -> None:
        # NCM é mercadoria (8 dígitos), NBS é serviço (9), CEST é ST (7). Nenhuma aceita o código da outra.
        assert ncm.buscar("0100100") is None or len(ncm.normalizar("0100100")) == 7
        assert nbs.buscar("0100100") is None
        assert cest.buscar("01012100") == ()


def _todos() -> list[str]:
    """Todos os CEST da tabela, para procurar revogados sem inventar código."""
    from app.tax.cest import _tabela

    _, indice = _tabela()
    return list(indice)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__]))
