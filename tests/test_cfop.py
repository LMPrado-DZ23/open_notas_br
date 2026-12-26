"""Tabela de CFOP: consulta, vigência, busca e a recusa única."""

from __future__ import annotations

from datetime import date
from functools import partial

import pytest
from app.tax import cfop

from tests.cfop_comum import por_vigencia

HOJE = date(2026, 12, 26)


@pytest.fixture
def com_vigencia(monkeypatch):
    return partial(por_vigencia, monkeypatch)


def test_total_grupos_e_utilizaveis() -> None:
    assert cfop.total() == 695
    assert sum(item.grupo for item in cfop.todos()) == 76
    assert "cfop" not in cfop.metadados()
    assert len(cfop.divergencias()) == 16


@pytest.mark.parametrize("codigo", ["5102", "5.102", " 5102 "])
def test_busca_por_codigo_com_e_sem_ponto(codigo: str) -> None:
    item = cfop.buscar(codigo)
    assert item is not None and item.codigo == "5102"
    assert (item.sentido, item.destino, item.grupo) == ("saida", "interna", False)


@pytest.mark.parametrize(
    "codigo", [None, "", "9999", "51.02", "5102x", "x5102", "510", "51020", "4102", "\uff15102"]
)
def test_codigo_que_nao_existe(codigo: str | None) -> None:
    assert cfop.buscar(codigo) is None


def test_redacao_da_nota_segue_a_data() -> None:
    item = cfop.buscar("7667")
    assert item is not None
    antiga, nova = item.redacao_em(date(2026, 1, 31)), item.redacao_em(date(2026, 2, 1))
    assert antiga is not None and antiga.ato == "Ajuste SINIEF 03/24"
    assert nova is not None and nova.ato == "Ajuste SINIEF 39/25"
    assert item.redacao_em(date(2024, 5, 31)) is None
    assert item.vigente_em(date(2024, 5, 31)) is True


def test_grupo_nao_tem_vigencia_declarada() -> None:
    item = cfop.buscar("5100")
    assert item is not None
    assert item.vigente_em(HOJE) is None and item.revogado_em(HOJE) is False


def test_vigencia_inclui_o_primeiro_e_o_ultimo_dia(com_vigencia) -> None:
    com_vigencia("5102", date(2020, 2, 1), date(2026, 12, 25))
    item = cfop.buscar("5102")
    assert item is not None
    dias = [date(2020, 1, 31), date(2020, 2, 1), date(2026, 12, 25), date(2026, 12, 26)]
    assert [item.vigente_em(d) for d in dias] == [False, True, True, False]
    assert [item.revogado_em(d) for d in dias] == [False, False, False, True]


@pytest.mark.parametrize("termo", ["5102", "5.102"])
def test_busca_poe_o_codigo_exato_primeiro(termo: str) -> None:
    assert cfop.buscar_texto(termo, quando=HOJE)[0].codigo == "5102"


def test_busca_por_texto_sem_acento_e_com_limite() -> None:
    achados = cfop.buscar_texto("DEVOLUCAO de venda", quando=HOJE, limite=3)
    assert len(achados) == 3
    assert all(item.titulo.startswith("Devolução de venda") for item in achados)
    assert cfop.buscar_texto("nada disso existe", quando=HOJE) == ()
    assert cfop.buscar_texto(" ", quando=HOJE) == ()
    assert cfop.buscar_texto(".", quando=HOJE) == ()


def test_busca_nao_traz_o_revogado_nem_o_futuro(com_vigencia) -> None:
    com_vigencia("5102", date(2006, 1, 1), date(2026, 12, 25))
    assert cfop.buscar_texto("5102", quando=HOJE) == ()
    assert cfop.buscar_texto("5102", quando=date(2026, 12, 25))[0].codigo == "5102"
    com_vigencia("5102", date(2026, 12, 27), None)
    assert cfop.buscar_texto("5102", quando=HOJE) == ()


def test_busca_traz_o_grupo() -> None:
    assert cfop.buscar_texto("5.100", quando=HOJE)[0].grupo is True


def test_indicador() -> None:
    assert (cfop.indicador("5202", "indDevol"), cfop.indicador("5102", "indDevol")) == (1, 0)
    assert cfop.indicador("5100", "indNFe") is None
    assert cfop.indicador("9999", "indNFe") is None


@pytest.mark.parametrize(
    ("codigo", "quando", "opcoes", "motivo"),
    [
        ("5102", HOJE, {}, None),
        ("9999", HOJE, {}, "não existe"),
        ("5.102", HOJE, {}, "não existe"),
        ("5100", HOJE, {}, "grupo"),
        ("5353", HOJE, {}, None),
        ("5353", HOJE, {"exige": "indNFe"}, "indNFe=0"),
        ("5102", HOJE, {"exige": "indNFe"}, None),
        ("5353", HOJE, {"exige": "indTransp"}, None),
        ("5102", HOJE, {"exige": "indTransp"}, "indTransp=0"),
        ("7552", date(2021, 5, 31), {}, "não vigora em 31/05/2021 (início 01/06/2021)"),
        ("7552", date(2021, 6, 1), {}, None),
        ("5102", HOJE, {"relacao": {"5353"}}, "relação"),
        ("5250", HOJE, {"relacao": {"5250"}}, None),
        ("9999", HOJE, {"relacao": {"9999"}}, None),
        ("7552", date(2021, 5, 31), {"relacao": {"7552"}}, "não vigora"),
    ],
)
def test_recusa(codigo: str, quando: date, opcoes: dict, motivo: str | None) -> None:
    recebido = cfop.recusa(codigo, quando, **opcoes)
    assert recebido is None if motivo is None else motivo in str(recebido)


def test_recusa_do_revogado_diz_o_fim(com_vigencia) -> None:
    com_vigencia("5102", date(2006, 1, 1), date(2026, 12, 25))
    assert cfop.recusa("5102", date(2026, 12, 25)) is None
    assert cfop.recusa("5102", HOJE) == (
        "não vigora em 26/12/2026 (início 01/01/2006 e fim 25/12/2026)"
    )


def test_listas_dos_leiautes_so_tem_codigo_da_tabela() -> None:
    """Contraprova das listas fechadas: se uma delas divergir da tabela, o motor aceita, mas isto tem de aparecer."""
    from app.contrato_v2 import regras
    from app.cte.comum import CFOP_DE_TRANSPORTE
    from app.nf3e.gerador import CFOP_NF3E
    from app.nfcom.pedido import CFOP_NFCOM
    from app.nfgas.pedido import CFOP_NFGAS

    leiautes = CFOP_DE_TRANSPORTE | CFOP_NFCOM | CFOP_NFGAS | CFOP_NF3E
    assert {c for c in leiautes if cfop.recusa(c, HOJE) is not None} == {"5250"}
    da_nfe = (
        regras.CFOP_NFCE_TRIBUTADA
        | regras.CFOP_NFCE_ST
        | regras.CFOP_DEVOLUCAO_SEM_REFERENCIA
        | regras.CFOP_IMPORTACAO_SEM_DI
        | regras.CFOP_IMPORTACAO_SEM_IPI_II
    )
    assert {c for c in da_nfe if cfop.recusa(c, HOJE, exige="indNFe") is not None} == set()
