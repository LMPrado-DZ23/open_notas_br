"""Catálogo cIndOp: consulta por (código, data) e a carga que recusa vigência ambígua.

Os números do catálogo versionado vêm da calculadora 1.7.3 (commit 0d4b073, até `V0074`): 66 linhas,
44 códigos; a tabela antiga do Anexo VII vale até 2026-12-06 e a nova desde 2026-12-07.
"""

from __future__ import annotations

import json
import zipfile
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from app.tax import indicadores_operacao as io
from app.tax.indicadores_operacao import CatalogoInvalido, IndicadorOperacao, Situacao
from scripts import extrair_nbs as xlsx

RAIZ = Path(__file__).resolve().parents[1]
ULTIMO_DIA_ANTIGA = date(2026, 12, 6)
PRIMEIRO_DIA_NOVA = date(2026, 12, 7)


@pytest.fixture
def catalogo_falso(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Aponta a carga para um arquivo do teste; o cache é limpo antes e depois."""
    caminho = tmp_path / "cindop.json"
    monkeypatch.setattr(io, "CAMINHO_DADOS", caminho)
    io._carregar.cache_clear()
    yield caminho
    io._carregar.cache_clear()


def _gravar(caminho: Path, *linhas: dict[str, str]) -> None:
    caminho.write_text(json.dumps({"indicadores": list(linhas)}), encoding="utf-8")


def _linha(id_: str, codigo: str, inicio: str, fim: str = "") -> dict[str, str]:
    return {"id": id_, "codigo": codigo, "inicio_vigencia": inicio, "fim_vigencia": fim}


class TestCatalogoVersionado:
    def test_procedencia_e_totais_do_arquivo(self) -> None:
        meta = io.metadados()
        assert meta["procedencia"]["versao"] == "1.7.3"
        assert meta["procedencia"]["commit"].startswith("0d4b073")
        assert meta["procedencia"]["ultima_migracao"] == "V0074__ajustes_vigencia_cindop.sql"
        assert meta["total"] == len(io.todos()) == 66
        assert meta["codigos_distintos"] == len({i.codigo for i in io.todos()}) == 44
        assert "INDICADOR_OPERACAO_IBS_CBS" in meta["fonte"]
        assert "Anexo VII" in meta["aviso"]

    def test_tabela_antiga_e_nova_na_fronteira(self) -> None:
        antigos = {i.codigo for i in io.vigentes_em(ULTIMO_DIA_ANTIGA)}
        novos = {i.codigo for i in io.vigentes_em(PRIMEIRO_DIA_NOVA)}
        assert len(antigos) == 26 and len(novos) == 40
        assert {"030103", "030104", "050103", "050104"} <= antigos - novos
        assert {"010101", "020202", "020102"} <= novos - antigos
        assert "100301" in antigos & novos

    def test_mesmo_codigo_muda_de_local_entre_as_tabelas(self) -> None:
        antes = io.buscar("030102", quando=ULTIMO_DIA_ANTIGA)
        depois = io.buscar("030102", quando=PRIMEIRO_DIA_NOVA)
        assert antes is not None and depois is not None
        assert antes.local_incidencia == "Endereço do Tomador/Adquirente"
        assert depois.local_incidencia == "Local da Prestação"
        assert depois.to_dict() == {
            "codigo": "030102",
            "tipo_operacao": depois.tipo_operacao,
            "local_incidencia": "Local da Prestação",
            "inicio_vigencia": "2026-12-07",
            "fim_vigencia": "",
        }

    @pytest.mark.parametrize(
        ("codigo", "quando", "esperada"),
        [
            ("100301", date(2026, 1, 1), Situacao.VIGENTE),
            ("100301", date(2030, 6, 1), Situacao.VIGENTE),
            ("030103", ULTIMO_DIA_ANTIGA, Situacao.VIGENTE),  # fim inclusivo
            ("030103", PRIMEIRO_DIA_NOVA, Situacao.FORA_DE_VIGENCIA),
            ("010101", ULTIMO_DIA_ANTIGA, Situacao.FORA_DE_VIGENCIA),  # ainda não começou
            ("010101", PRIMEIRO_DIA_NOVA, Situacao.VIGENTE),
            ("100301", date(2025, 12, 31), Situacao.FORA_DE_VIGENCIA),
            ("000001", PRIMEIRO_DIA_NOVA, Situacao.INEXISTENTE),
            ("10030", PRIMEIRO_DIA_NOVA, Situacao.INEXISTENTE),
        ],
    )
    def test_situacao_por_codigo_e_data(
        self, codigo: str, quando: date, esperada: Situacao
    ) -> None:
        assert io.situacao(codigo, quando=quando) is esperada
        assert (io.buscar(codigo, quando=quando) is not None) is (esperada is Situacao.VIGENTE)


class TestContraprovaAnexoVii:
    """A tabela nova do catálogo (vinda da calculadora) contra o Anexo VII oficial guardado em `sources/`.

    `F-ANEXO-VII-INDOp-1.03.00` (NT-009, CGNFS-e) é outra fonte oficial do mesmo dado: os 40 códigos
    dela têm de ser exatamente os 40 vigentes no catálogo desde 2026-12-07. O local de incidência só
    difere em notação (`-` lá, `NÃO DEFINIDO` aqui; detalhe entre parênteses lá), por isso não é comparado.
    """

    def test_codigos_vigentes_sao_os_do_anexo_vii_v1_03_00(self) -> None:
        planilha = RAIZ / "sources" / "oficiais" / "anexo-vii-indop-ibscbs-v1.03.00-nt009.xlsx"
        with zipfile.ZipFile(planilha) as pacote:
            linhas = xlsx._linhas(
                pacote, xlsx._aba(pacote, "cIndOp Public"), xlsx._textos_compartilhados(pacote)
            )
        assert linhas[0][0] == "Código indOp"
        anexo = {linha[0] for linha in linhas[1:] if linha and linha[0]}

        assert len(anexo) == 40
        assert {i.codigo for i in io.vigentes_em(PRIMEIRO_DIA_NOVA)} == anexo


class TestVigenciaDeUmaVersao:
    @pytest.mark.parametrize(
        ("inicio", "fim", "quando", "vale"),
        [
            ("2026-12-07", "", date(2026, 12, 7), True),
            ("2026-12-07", "", date(2026, 12, 6), False),
            ("2026-01-01", "2026-12-06", date(2026, 12, 6), True),
            ("2026-01-01", "2026-12-06", date(2026, 12, 7), False),
        ],
    )
    def test_inicio_e_fim_inclusivos(self, inicio: str, fim: str, quando: date, vale: bool) -> None:
        versao = IndicadorOperacao(
            id="1", codigo="100301", inicio_vigencia=inicio, fim_vigencia=fim
        )
        assert versao.vigente_em(quando) is vale


class TestCargaRecusa:
    def test_versoes_em_sequencia_carregam(self, catalogo_falso: Path) -> None:
        _gravar(
            catalogo_falso,
            _linha("2", "100301", "2026-12-07"),
            _linha("1", "100301", "2026-01-01", "2026-12-06"),
        )
        assert [i.id for i in io.todos()] == ["2", "1"]

    @pytest.mark.parametrize(
        "linhas",
        [
            # anterior sem fim: as duas valeriam ao mesmo tempo
            (_linha("1", "100301", "2026-01-01"), _linha("2", "100301", "2026-12-07")),
            # fim no dia em que a seguinte começa
            (
                _linha("1", "100301", "2026-01-01", "2026-12-07"),
                _linha("2", "100301", "2026-12-07"),
            ),
        ],
    )
    def test_vigencias_sobrepostas(
        self, catalogo_falso: Path, linhas: tuple[dict[str, str], ...]
    ) -> None:
        _gravar(catalogo_falso, *linhas)
        with pytest.raises(CatalogoInvalido, match="100301 com vigências sobrepostas"):
            io.todos()

    def test_linha_sem_inicio(self, catalogo_falso: Path) -> None:
        _gravar(catalogo_falso, _linha("1", "100301", ""))
        with pytest.raises(CatalogoInvalido, match="sem início de vigência"):
            io.todos()
