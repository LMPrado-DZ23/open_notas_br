"""Contraprova NBS/NCM/municípios contra a calculadora: o relatório conta certo cada tipo de divergência.

O CI não tem a cópia da calculadora, então a contraprova real é manual (números em
`docs/REFERENCIAS.md`). Aqui uma calculadora em miniatura, com as três tabelas criadas por migração, e
arquivos nossos em miniatura provam que o script separa: código só de um lado, vigência diferente,
vigente só de um lado e texto diferente — e que as convenções de "sem fim" das duas fontes
(`9999-12-31` e `31/12/9999`) não viram divergência falsa.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import pytest
from scripts import calculadora_rtc
from scripts import contraprova_calculadora as cp

COMMIT_FALSO = "0" * 39 + "3"

TABELAS = """
CREATE TABLE NBS (NBS_CD TEXT PRIMARY KEY, NBS_DESCRICAO TEXT NOT NULL, NBS_INICIO_VIGENCIA TEXT NOT NULL,
                  NBS_FIM_VIGENCIA TEXT);
CREATE TABLE NCM (NCM_CD TEXT PRIMARY KEY, NCM_DESCRICAO TEXT NOT NULL, NCM_INICIO_VIGENCIA TEXT NOT NULL,
                  NCM_FIM_VIGENCIA TEXT);
CREATE TABLE MUNICIPIO (MUNI_CD INTEGER PRIMARY KEY, MUNI_NOME TEXT NOT NULL, MUNI_INICIO_VIGENCIA TEXT,
                        MUNI_FIM_VIGENCIA TEXT);
INSERT INTO NBS VALUES
 ('101', 'Serviços de construção', '2026-01-01', NULL),
 ('101011000', 'Construção residencial', '2026-01-01', NULL),
 ('109044000', 'Serviços de retrocessão', '2026-01-01', NULL),
 ('103013900', 'Alimentação sob contrato não classificado', '2026-01-01', NULL);
INSERT INTO NCM VALUES
 ('01', 'Animais vivos', '2022-04-01', '9999-12-31'),
 ('01012100', 'Reprodutores de raça pura', '2022-04-01', '9999-12-31'),
 ('59039000', '- Outros', '2022-04-01', '2026-01-31'),
 ('39139050', 'Quitosana', '2026-02-01T00:00:00', NULL),
 ('85181020', 'Outros microfones', '2026-10-01T00:00:00', '9999-12-31T00:00:00');
INSERT INTO MUNICIPIO VALUES
 (5208707, 'Goiânia', '1980-01-01T00:00:00', NULL),
 (353950910, 'Ibitiúva', '1980-01-01T00:00:00', '2000-04-11T00:00:00'),
 (9999999, 'EXTERIOR', '1993-01-04T00:00:00', NULL),
 (2401206, 'Arês', '1980-01-01T00:00:00', NULL);
"""

NBS_NOSSA = [
    {
        "codigo": "101011000",
        "descricao": "Construção  residencial",
        "formato_origem": "1.0101.10.00",
    },
    {
        "codigo": "103013900",
        "descricao": "Alimentação sob contrato, não classificados",
        "formato_origem": "x",
    },
    {"codigo": "199999999", "descricao": "Só no Anexo B", "formato_origem": "x"},
]
NCM_NOSSA = [
    {"codigo": "01", "descricao": "Animais vivos", "inicio": "01/04/2022", "fim": "31/12/9999"},
    {
        "codigo": "01012100",
        "descricao": "Reprodutores de raça pura",
        "inicio": "01/04/2022",
        "fim": "31/12/9999",
    },
    {"codigo": "39139050", "descricao": "Quitosana", "inicio": "01/10/2026", "fim": "31/12/9999"},
    {
        "codigo": "85181020",
        "descricao": "Outros microfones",
        "inicio": "01/10/2026",
        "fim": "31/12/9999",
    },
]
MUNICIPIOS_NOSSOS = [
    {"codigo_ibge": "5208707", "nome": "Goiânia", "uf": "GO"},
    {"codigo_ibge": "2401206", "nome": "Arez", "uf": "RN"},
]


def _gz(caminho: Path, chave: str, linhas: list[dict[str, str]]) -> Path:
    caminho.write_bytes(gzip.compress(json.dumps({chave: linhas}).encode("utf-8")))
    return caminho


@pytest.fixture
def calculadora(tmp_path: Path) -> Path:
    raiz = tmp_path / "calc"
    (raiz / "flyway" / "sql" / "criacao").mkdir(parents=True)
    (raiz / "flyway" / "sql" / "manutencao").mkdir(parents=True)
    (raiz / calculadora_rtc.ARQUIVO_BASE).write_text("SELECT 1;", encoding="utf-8")
    (raiz / "flyway" / "sql" / "manutencao" / "V1__tabelas.sql").write_text(
        TABELAS, encoding="utf-8"
    )
    (raiz / "pom.xml").write_text(
        '<project xmlns="http://maven.apache.org/POM/4.0.0"><version>1.7.3</version></project>',
        encoding="utf-8",
    )
    return raiz


@pytest.fixture
def nossas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cp, "NBS", _gz(tmp_path / "nbs.json.gz", "nbs", NBS_NOSSA))
    monkeypatch.setattr(cp, "NCM", _gz(tmp_path / "ncm.json.gz", "ncm", NCM_NOSSA))
    municipios = tmp_path / "municipios.json"
    municipios.write_text(json.dumps(MUNICIPIOS_NOSSOS), encoding="utf-8")
    monkeypatch.setattr(cp, "MUNICIPIOS", municipios)
    monkeypatch.setattr(calculadora_rtc, "commit", lambda _raiz: COMMIT_FALSO)


@pytest.mark.usefixtures("nossas")
class TestRelatorio:
    @pytest.fixture
    def saida(self, calculadora: Path) -> dict[str, Any]:
        conexao, _ = calculadora_rtc.reconstruir(calculadora)
        return cp.relatorio(conexao, momento="2026-12-12")

    def test_nbs_separa_nivel_da_dps_e_texto(self, saida: dict[str, Any]) -> None:
        todos = saida["nbs"]["todos_os_niveis"]
        assert todos["so_na_calculadora"] == {"total": 2, "codigos": ["101", "109044000"]}
        assert todos["so_na_nossa"] == {"total": 1, "codigos": ["199999999"]}
        # Espaço repetido não é divergência; vírgula e plural são.
        assert todos["texto_diferente"] == {"total": 1, "codigos": ["103013900"]}
        # A nossa NBS não declara vigência: nada a comparar, e tudo que está na lista vale.
        assert todos["vigencia_diferente"]["total"] == 0
        assert todos["vigente_so_na_nossa"]["codigos"] == ["199999999"]
        dps = saida["nbs"]["nivel_dps_9_digitos"]
        assert dps["so_na_calculadora"]["codigos"] == ["109044000"]
        assert (dps["calculadora"], dps["nossa"], dps["em_comum"]) == (3, 3, 2)

    def test_ncm_convencoes_de_sem_fim_nao_divergem(self, saida: dict[str, Any]) -> None:
        item = saida["ncm"]["nivel_item_8_digitos"]
        assert item["so_na_calculadora"]["codigos"] == ["59039000"]
        assert item["vigencia_diferente"] == {
            "total": 1,
            "casos": [
                {
                    "codigo": "39139050",
                    "calculadora": ("2026-02-01", ""),
                    "nossa": ("2026-10-01", ""),
                }
            ],
        }
        # Extinto na calculadora em 2026-01-31: não é vigente em lado nenhum.
        assert item["vigente_so_na_calculadora"]["total"] == 0
        assert saida["ncm"]["todos_os_niveis"]["em_comum"] == 4

    def test_municipios(self, saida: dict[str, Any]) -> None:
        mun = saida["municipios"]
        assert mun["so_na_calculadora"]["codigos"] == ["353950910", "9999999"]
        assert mun["so_na_nossa"]["total"] == 0
        assert mun["vigente_so_na_calculadora"]["codigos"] == ["9999999"]
        assert mun["texto_diferente"]["codigos"] == ["2401206"]


class TestLinha:
    def test_amostra_limitada_mas_total_inteiro(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(cp, "AMOSTRA", 1)
        resumo = cp.comparar(
            {c: cp.Linha(c, "x") for c in ("1", "2", "3")}, {}, momento="2026-12-12"
        )
        assert resumo["so_na_calculadora"] == {"total": 3, "codigos": ["1"]}

    @pytest.mark.parametrize(
        ("inicio", "fim", "momento", "vale"),
        [
            (None, None, "1900-01-01", True),
            ("2026-01-01", "", "2026-01-01", True),
            ("2026-01-01", "", "2025-12-31", False),
            ("2026-01-01", "2026-01-31", "2026-01-31", True),
            ("2026-01-01", "2026-01-31", "2026-02-01", False),
        ],
    )
    def test_vigencia_inclusiva(
        self, inicio: str | None, fim: str | None, momento: str, vale: bool
    ) -> None:
        assert cp.Linha("1", "x", inicio, fim).vigente_em(momento) is vale

    @pytest.mark.parametrize(
        ("valor", "iso"),
        [
            (None, ""),
            ("9999-12-31", ""),
            ("9999-12-31T00:00:00", ""),
            ("31/12/9999", ""),
            ("01/10/2026", "2026-10-01"),
            ("2026-02-01T00:00:00", "2026-02-01"),
            ("2026-02-01", "2026-02-01"),
        ],
    )
    def test_datas_das_duas_fontes(self, valor: str | None, iso: str) -> None:
        assert cp.data_iso(valor) == iso


@pytest.mark.usefixtures("nossas")
class TestPrincipal:
    def test_imprime_json_com_procedencia(
        self, calculadora: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cp.principal(["x", str(calculadora), "2026-12-12"]) == 0
        saida = json.loads(capsys.readouterr().out)
        assert saida["procedencia"]["commit"] == COMMIT_FALSO
        assert saida["data_referencia"] == "2026-12-12"
        assert set(saida) == {"procedencia", "data_referencia", "nbs", "ncm", "municipios"}

    def test_sem_data_usa_hoje(self, calculadora: Path, capsys: pytest.CaptureFixture[str]) -> None:
        assert cp.principal(["x", str(calculadora)]) == 0
        assert json.loads(capsys.readouterr().out)["data_referencia"] == cp.date.today().isoformat()

    def test_data_invalida(self, calculadora: Path, capsys: pytest.CaptureFixture[str]) -> None:
        assert cp.principal(["x", str(calculadora), "12/12/2026"]) == 2
        assert "data de referência inválida" in capsys.readouterr().err

    def test_argumentos_errados(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cp.principal(["x"]) == 2
        assert "Uso" in capsys.readouterr().out

    def test_calculadora_que_nao_reconstroi(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cp.principal(["x", str(tmp_path)]) == 1
        assert "contraprova recusada" in capsys.readouterr().err
