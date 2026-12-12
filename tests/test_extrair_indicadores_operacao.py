"""Extração do catálogo cIndOp: o estado final do banco da calculadora, com vigência sem ambiguidade.

A tabela `INDICADOR_OPERACAO_IBS_CBS` não existe no arquivo-base da calculadora: nasce numa migração
e muda de vigência em outras. A calculadora em miniatura abaixo reproduz isso — tabela criada por
`V20`, encerramento da primeira versão e abertura da segunda por `V43`, código excluído por `V54` — e
confere que o extrator chega ao estado final e recusa gravar quando a vigência ficaria ambígua.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from scripts import calculadora_rtc
from scripts import extrair_indicadores_operacao as ex

COMMIT_FALSO = "0" * 39 + "2"

ESQUEMA_BASE = """
CREATE TABLE VERSAO_BASE_DADO (VRBD_ID INTEGER PRIMARY KEY, VRBD_DESCRICAO TEXT NOT NULL);
INSERT INTO VERSAO_BASE_DADO VALUES (1, 'base');
"""

CRIA_TABELA = """
CREATE TABLE INDICADOR_OPERACAO_IBS_CBS (
    IOIC_ID INTEGER NOT NULL PRIMARY KEY,
    IOIC_CD TEXT NOT NULL,
    IOIC_LOCAL_INCIDENCIA TEXT NOT NULL,
    IOIC_INICIO_VIGENCIA TEXT NOT NULL,
    IOIC_FIM_VIGENCIA TEXT DEFAULT NULL,
    IOIC_TIPO_OPERACAO TEXT NULL
);
INSERT INTO INDICADOR_OPERACAO_IBS_CBS VALUES
 (1, '100301', 'Endereço do Tomador/Adquirente', '2026-01-01', NULL, 'Demais serviços, em operações onerosas'),
 (2, '030102', 'Endereço do Tomador/Adquirente', '2026-01-01', NULL, 'Serviço sobre a pessoa'),
 (3, '030103', 'Endereço do Destinatário', '2026-01-01', NULL, 'Serviço sobre a pessoa'),
 (4, '999999', 'Código que a Receita excluiu', '2026-01-01', NULL, NULL);
"""

MIGRACOES = {
    "V20__estrutura_indop.sql": CRIA_TABELA,
    # A tabela nova entra no dia seguinte ao fim da antiga, como na V0074 da calculadora.
    "V43__vigencia_nova_tabela.sql": (
        "UPDATE INDICADOR_OPERACAO_IBS_CBS SET IOIC_FIM_VIGENCIA = '2026-12-06' WHERE IOIC_ID IN (1, 2, 3);\n"
        "INSERT INTO INDICADOR_OPERACAO_IBS_CBS VALUES "
        "(5, '100301', 'Endereço do Tomador/Adquirente', '2026-12-07', NULL, 'Demais serviços'),"
        "(6, '030102', 'Local da Prestação', '2026-12-07', NULL, 'Serviço sobre a pessoa'),"
        "(7, '010101', 'Estabelecimento do Prestador/Fornecedor', '2026-12-07', NULL, 'Bem Móvel Material');"
    ),
    "V54__exclusao.sql": "DELETE FROM INDICADOR_OPERACAO_IBS_CBS WHERE IOIC_CD = '999999';",
}

POM = """<?xml version='1.0' encoding='UTF-8'?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <parent><version>4.1.2</version></parent>
  <version>1.7.3</version>
</project>
"""


def _calculadora(raiz: Path, migracoes: dict[str, str] | None = None) -> Path:
    criacao = raiz / "flyway" / "sql" / "criacao"
    manutencao = raiz / "flyway" / "sql" / "manutencao"
    criacao.mkdir(parents=True)
    manutencao.mkdir(parents=True)
    (criacao / "B0001__sistema_tributario_completo.sql").write_text(ESQUEMA_BASE, encoding="utf-8")
    for nome, sql in (MIGRACOES if migracoes is None else migracoes).items():
        (manutencao / nome).write_text(sql, encoding="utf-8")
    (raiz / "pom.xml").write_text(POM, encoding="utf-8")
    return raiz


def _com_migracao_extra(raiz: Path, sql: str) -> Path:
    return _calculadora(raiz, {**MIGRACOES, "V99__extra.sql": sql})


@pytest.fixture
def calculadora(tmp_path: Path) -> Path:
    return _calculadora(tmp_path / "calc")


@pytest.fixture
def commit_fixo(monkeypatch: pytest.MonkeyPatch) -> None:
    # O extrator usa a procedência do módulo comum: trocar o `commit` dele precisa valer na chamada.
    monkeypatch.setattr(calculadora_rtc, "commit", lambda _raiz: COMMIT_FALSO)


class TestEstadoFinal:
    def test_le_a_tabela_criada_por_migracao_no_estado_final(self, calculadora: Path) -> None:
        conexao, aplicadas = calculadora_rtc.reconstruir(calculadora)
        registros = ex.extrair(conexao)

        assert len(aplicadas) == 3
        assert "999999" not in {r["codigo"] for r in registros}, "código excluído não entra"
        assert [(r["codigo"], r["inicio_vigencia"], r["fim_vigencia"]) for r in registros] == [
            ("010101", "2026-12-07", ""),
            ("030102", "2026-01-01", "2026-12-06"),
            ("030102", "2026-12-07", ""),
            ("030103", "2026-01-01", "2026-12-06"),
            ("100301", "2026-01-01", "2026-12-06"),
            ("100301", "2026-12-07", ""),
        ]

    def test_versoes_do_mesmo_codigo_guardam_o_proprio_local(self, calculadora: Path) -> None:
        conexao, _ = calculadora_rtc.reconstruir(calculadora)
        locais = [r["local_incidencia"] for r in ex.extrair(conexao) if r["codigo"] == "030102"]
        assert locais == ["Endereço do Tomador/Adquirente", "Local da Prestação"]

    def test_tipo_de_operacao_nulo_vira_texto_vazio(self, tmp_path: Path) -> None:
        raiz = _com_migracao_extra(
            tmp_path / "calc",
            "INSERT INTO INDICADOR_OPERACAO_IBS_CBS VALUES (8, '120101', 'NÃO DEFINIDO', '2026-12-07', NULL, NULL);",
        )
        conexao, _ = calculadora_rtc.reconstruir(raiz)
        novo = next(r for r in ex.extrair(conexao) if r["codigo"] == "120101")
        assert novo["tipo_operacao"] == ""
        assert set(novo) == {
            "id",
            "codigo",
            "tipo_operacao",
            "local_incidencia",
            "inicio_vigencia",
            "fim_vigencia",
        }


class TestRecusa:
    @pytest.mark.parametrize(
        ("sql", "trecho"),
        [
            (
                "UPDATE INDICADOR_OPERACAO_IBS_CBS SET IOIC_CD = '1003' WHERE IOIC_ID = 1;",
                "6 dígitos",
            ),
            (
                "UPDATE INDICADOR_OPERACAO_IBS_CBS SET IOIC_INICIO_VIGENCIA = '07/12/2026' WHERE IOIC_ID = 5;",
                "inicio_vigencia",
            ),
            (
                "UPDATE INDICADOR_OPERACAO_IBS_CBS SET IOIC_FIM_VIGENCIA = '2026-12-06 00:00' WHERE IOIC_ID = 1;",
                "fim_vigencia",
            ),
            (
                "UPDATE INDICADOR_OPERACAO_IBS_CBS SET IOIC_INICIO_VIGENCIA = '' WHERE IOIC_ID = 7;",
                "sem início",
            ),
            (
                "INSERT INTO INDICADOR_OPERACAO_IBS_CBS VALUES (9, '010101', 'x', '2026-12-07', NULL, 'x');",
                r"010101 com início 2026-12-07 em mais de uma linha",
            ),
            # Primeira versão sem fim: a segunda passa a valer junto com ela.
            (
                "UPDATE INDICADOR_OPERACAO_IBS_CBS SET IOIC_FIM_VIGENCIA = NULL WHERE IOIC_ID = 2;",
                r"030102 com vigências sobrepostas",
            ),
            # Fim no mesmo dia do início da seguinte: o fim é inclusivo, o dia teria duas versões.
            (
                "UPDATE INDICADOR_OPERACAO_IBS_CBS SET IOIC_FIM_VIGENCIA = '2026-12-07' WHERE IOIC_ID = 1;",
                r"100301 com vigências sobrepostas",
            ),
        ],
    )
    def test_dado_que_deixaria_a_vigencia_ambigua(
        self, tmp_path: Path, sql: str, trecho: str
    ) -> None:
        raiz = _com_migracao_extra(tmp_path / "calc", sql)
        conexao, _ = calculadora_rtc.reconstruir(raiz)
        with pytest.raises(calculadora_rtc.ErroExtracao, match=trecho):
            ex.extrair(conexao)

    def test_tabela_ausente_vira_erro_de_extracao(self) -> None:
        with pytest.raises(calculadora_rtc.ErroExtracao, match="leitura de INDICADOR_OPERACAO"):
            ex.extrair(sqlite3.connect(":memory:"))

    def test_id_nao_numerico(self) -> None:
        conexao = sqlite3.connect(":memory:")
        conexao.executescript(
            CRIA_TABELA.replace("IOIC_ID INTEGER NOT NULL PRIMARY KEY", "IOIC_ID TEXT PRIMARY KEY")
            + "UPDATE INDICADOR_OPERACAO_IBS_CBS SET IOIC_ID = 'x1' WHERE IOIC_ID = '1';"
        )
        with pytest.raises(calculadora_rtc.ErroExtracao, match="id não numérico"):
            ex.extrair(conexao)


@pytest.mark.usefixtures("commit_fixo")
class TestPrincipal:
    def test_grava_catalogo_com_procedencia(self, calculadora: Path, tmp_path: Path) -> None:
        destino = tmp_path / "saida" / "cindop.json"
        assert ex.principal(["x", str(calculadora), str(destino)]) == 0

        conteudo = json.loads(destino.read_text(encoding="utf-8"))
        assert conteudo["procedencia"] == {
            "repositorio": "https://github.com/ReceitaFederal/calculadora-rtc-regime-regular",
            "licenca": "MIT",
            "commit": COMMIT_FALSO,
            "versao": "1.7.3",
            "arquivo_base": "flyway/sql/criacao/B0001__sistema_tributario_completo.sql",
            "migracoes_aplicadas": 3,
            "ultima_migracao": "V54__exclusao.sql",
        }
        assert conteudo["gerado_por"] == "scripts/extrair_indicadores_operacao.py"
        assert conteudo["total"] == len(conteudo["indicadores"]) == 6
        assert conteudo["codigos_distintos"] == 4
        assert destino.read_text(encoding="utf-8").endswith("}\n")

    def test_argumentos_errados(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert ex.principal(["x"]) == 2
        assert "Uso" in capsys.readouterr().out

    def test_erro_de_extracao_nao_grava(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert ex.principal(["x", str(tmp_path), str(tmp_path / "c.json")]) == 1
        assert "extração recusada" in capsys.readouterr().err
        assert not (tmp_path / "c.json").exists()

    def test_tabela_vazia_nao_grava(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        raiz = _com_migracao_extra(tmp_path / "calc", "DELETE FROM INDICADOR_OPERACAO_IBS_CBS;")
        assert ex.principal(["x", str(raiz), str(tmp_path / "c.json")]) == 1
        assert "nenhum indicador" in capsys.readouterr().err
        assert not (tmp_path / "c.json").exists()
