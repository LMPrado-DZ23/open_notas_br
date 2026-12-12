"""Extração do catálogo cClassTrib: o estado final do banco, não o arquivo-base.

A calculadora oficial monta o banco com o Flyway: `B0001` e depois as migrações
`V*.sql`, que incluem, alteram e excluem classificações. Estes testes montam uma
calculadora em miniatura com os mesmos mecanismos (ordem numérica de versão,
`PRAGMA defer_foreign_keys` que só vale dentro de transação, `PRAGMA foreign_keys`
fora dela) e conferem que o script chega ao estado final — e que recusa gravar
quando a reconstrução não fecha.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from scripts import extrair_classificacoes as ex

RAIZ_PROJETO = Path(__file__).resolve().parents[1]
COMMIT_FALSO = "0" * 39 + "1"

ESQUEMA = """
PRAGMA foreign_keys = OFF;
CREATE TABLE SITUACAO_TRIBUTARIA (SITR_ID INTEGER PRIMARY KEY, SITR_CD TEXT NOT NULL);
CREATE TABLE CLASSIFICACAO_TRIBUTARIA (
    CLTR_ID INTEGER PRIMARY KEY,
    CLTR_CD TEXT NOT NULL,
    CLTR_DESCRICAO TEXT NOT NULL,
    CLTR_SITR_ID INTEGER NOT NULL REFERENCES SITUACAO_TRIBUTARIA(SITR_ID),
    CLTR_TIPO_ALIQUOTA TEXT,
    CLTR_NOMENCLATURA TEXT,
    CLTR_INICIO_VIGENCIA TEXT NOT NULL,
    CLTR_FIM_VIGENCIA TEXT,
    CLTR_ANEXO TEXT
);
INSERT INTO SITUACAO_TRIBUTARIA VALUES (1, '000'), (2, '200');
INSERT INTO CLASSIFICACAO_TRIBUTARIA VALUES
 (1, '000001', 'Tributada integralmente', 1, 'Padrão', 'NBS', '2026-01-01', NULL, NULL),
 (2, '000001', 'Primeiro fornecimento', 1, 'Padrão', 'NCM', '2027-01-01', NULL, NULL),
 (3, '200450', 'Código que a Receita excluiu depois', 2, 'Reduzida', 'NBS', '2026-01-01', NULL, '3'),
 (4, '220001', 'Encerrado no primeiro dia', 2, 'Reduzida', 'NBS', '2026-01-01', '2026-01-01', NULL);
PRAGMA foreign_keys = ON;
"""

MIGRACOES = {
    # V9 cria o código e V10 o altera: em ordem de texto, V10 viria antes de V9 e falharia.
    "V9__inclusao.sql": (
        "INSERT INTO CLASSIFICACAO_TRIBUTARIA VALUES "
        "(5, '811001', 'Novo código', 2, 'Reduzida', 'NBS', '2026-01-01', NULL, NULL);"
    ),
    "V10__ajuste.sql": (
        "UPDATE CLASSIFICACAO_TRIBUTARIA SET CLTR_DESCRICAO = 'Novo código, redação final' "
        "WHERE CLTR_CD = '811001';"
    ),
    # Troca o pai antes do filho: só passa porque o script roda numa transação.
    "V11__troca_situacao.sql": (
        "PRAGMA defer_foreign_keys = ON;\n"
        "DELETE FROM SITUACAO_TRIBUTARIA WHERE SITR_ID = 2;\n"
        "INSERT INTO SITUACAO_TRIBUTARIA VALUES (2, '200');\n"
    ),
    "V12__exclusao.sql": "DELETE FROM CLASSIFICACAO_TRIBUTARIA WHERE CLTR_CD = '200450';",
    "LEIA-ME.sql": "isto não é migração e não deve rodar",
}

POM = """<?xml version='1.0' encoding='UTF-8'?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <parent><artifactId>spring-boot-starter-parent</artifactId><version>4.1.2</version></parent>
  <artifactId>CalculadorTributo</artifactId>
  <version>1.7.3</version>
</project>
"""


def _calculadora(raiz: Path, migracoes: dict[str, str] | None = None) -> Path:
    criacao = raiz / "flyway" / "sql" / "criacao"
    manutencao = raiz / "flyway" / "sql" / "manutencao"
    criacao.mkdir(parents=True)
    manutencao.mkdir(parents=True)
    (criacao / "beforeMigrate.sql").write_text("PRAGMA foreign_keys = ON;\n", encoding="utf-8")
    (criacao / "B0001__sistema_tributario_completo.sql").write_text(ESQUEMA, encoding="utf-8")
    (criacao / "afterMigrate.sql").write_text(
        "CREATE INDEX IF NOT EXISTS idx_cltr ON CLASSIFICACAO_TRIBUTARIA (CLTR_CD);\n",
        encoding="utf-8",
    )
    for nome, sql in (MIGRACOES if migracoes is None else migracoes).items():
        (manutencao / nome).write_text(sql, encoding="utf-8")
    (raiz / "pom.xml").write_text(POM, encoding="utf-8")
    return raiz


@pytest.fixture
def calculadora(tmp_path: Path) -> Path:
    return _calculadora(tmp_path / "calc")


@pytest.fixture
def commit_fixo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ex, "_commit", lambda _raiz: COMMIT_FALSO)


class TestEstadoFinal:
    def test_migracoes_seguem_a_ordem_numerica_de_versao(self, calculadora: Path) -> None:
        nomes = [p.name for p in ex.migracoes(calculadora)]
        assert nomes == [
            "V9__inclusao.sql",
            "V10__ajuste.sql",
            "V11__troca_situacao.sql",
            "V12__exclusao.sql",
        ]

    def test_le_o_estado_depois_das_migracoes_e_nao_o_arquivo_base(self, calculadora: Path) -> None:
        conexao, aplicadas = ex.reconstruir(calculadora)
        registros = ex.extrair(conexao)
        codigos = {r["codigo"] for r in registros}

        assert len(aplicadas) == 4
        assert "811001" in codigos, "código criado por migração precisa entrar"
        assert "200450" not in codigos, (
            "código excluído por migração não pode continuar no catálogo"
        )
        novo = next(r for r in registros if r["codigo"] == "811001")
        assert novo["descricao"] == "Novo código, redação final"

    def test_preserva_versoes_e_fim_de_vigencia(self, calculadora: Path) -> None:
        conexao, _ = ex.reconstruir(calculadora)
        registros = ex.extrair(conexao)

        versoes = [r for r in registros if r["codigo"] == "000001"]
        assert [v["inicio_vigencia"] for v in versoes] == ["2026-01-01", "2027-01-01"]
        encerrado = next(r for r in registros if r["codigo"] == "220001")
        assert encerrado["fim_vigencia"] == "2026-01-01"
        assert versoes[0]["fim_vigencia"] == "" and versoes[0]["anexo"] == ""
        assert all(isinstance(v, str) for r in registros for v in r.values())

    def test_sem_callbacks_do_flyway_ainda_reconstroi(self, calculadora: Path) -> None:
        (calculadora / "flyway" / "sql" / "criacao" / "beforeMigrate.sql").unlink()
        (calculadora / "flyway" / "sql" / "criacao" / "afterMigrate.sql").unlink()
        conexao, _ = ex.reconstruir(calculadora)
        assert ex.extrair(conexao)


class TestRecusa:
    def test_sem_arquivo_base(self, tmp_path: Path) -> None:
        with pytest.raises(ex.ErroExtracao, match="arquivo-base"):
            ex.reconstruir(tmp_path)

    def test_migracao_quebrada_cita_o_arquivo(self, tmp_path: Path) -> None:
        raiz = _calculadora(
            tmp_path / "calc", {"V2__ruim.sql": "UPDATE TABELA_QUE_NAO_EXISTE SET X = 1;"}
        )
        with pytest.raises(ex.ErroExtracao, match=r"V2__ruim\.sql"):
            ex.reconstruir(raiz)

    def test_chave_orfa_ao_fim_recusa(self, tmp_path: Path) -> None:
        orfa = (
            "PRAGMA foreign_keys = OFF;\n"
            "INSERT INTO CLASSIFICACAO_TRIBUTARIA VALUES "
            "(9, '999001', 'Órfã', 77, 'Padrão', 'NBS', '2026-01-01', NULL, NULL);\n"
            "PRAGMA foreign_keys = ON;\n"
        )
        raiz = _calculadora(tmp_path / "calc", {"V2__orfa.sql": orfa})
        with pytest.raises(ex.ErroExtracao, match="órfã"):
            ex.reconstruir(raiz)

    @pytest.mark.parametrize(
        ("sql", "trecho"),
        [
            (
                "UPDATE CLASSIFICACAO_TRIBUTARIA SET CLTR_CD = '12345' WHERE CLTR_ID = 1;",
                "6 dígitos",
            ),
            (
                "UPDATE CLASSIFICACAO_TRIBUTARIA SET CLTR_INICIO_VIGENCIA = '01/01/2026' WHERE CLTR_ID = 1;",
                "inicio_vigencia",
            ),
            (
                "UPDATE CLASSIFICACAO_TRIBUTARIA SET CLTR_FIM_VIGENCIA = '2026-12-31 00:00' WHERE CLTR_ID = 1;",
                "fim_vigencia",
            ),
        ],
    )
    def test_dado_fora_do_formato(self, tmp_path: Path, sql: str, trecho: str) -> None:
        raiz = _calculadora(tmp_path / "calc", {"V2__formato.sql": sql})
        conexao, _ = ex.reconstruir(raiz)
        with pytest.raises(ex.ErroExtracao, match=trecho):
            ex.extrair(conexao)

    def test_sem_nenhuma_migracao(self, tmp_path: Path) -> None:
        raiz = _calculadora(tmp_path / "calc", {})
        with pytest.raises(ex.ErroExtracao, match="nenhuma migração"):
            ex.migracoes(raiz)

    @pytest.mark.parametrize(
        "nome", ["V2_sem_dois_sublinhados.sql", "V1.2__pontuada.sql", "Vx__a.sql"]
    )
    def test_migracao_com_nome_fora_do_padrao(self, tmp_path: Path, nome: str) -> None:
        raiz = _calculadora(tmp_path / "calc", {"V2__ok.sql": "SELECT 1;", nome: "SELECT 1;"})
        with pytest.raises(ex.ErroExtracao, match="fora do padrão"):
            ex.migracoes(raiz)

    def test_versao_de_migracao_duplicada(self, tmp_path: Path) -> None:
        raiz = _calculadora(
            tmp_path / "calc", {"V2__a.sql": "SELECT 1;", "V0002__b.sql": "SELECT 1;"}
        )
        with pytest.raises(ex.ErroExtracao, match="versão 2 duplicada"):
            ex.migracoes(raiz)

    def test_tabela_ausente_vira_erro_de_extracao(self) -> None:
        conexao = sqlite3.connect(":memory:")
        with pytest.raises(ex.ErroExtracao, match="leitura de CLASSIFICACAO_TRIBUTARIA"):
            ex.extrair(conexao)

    def test_id_nao_numerico(self) -> None:
        # Hoje CLTR_ID é INTEGER PRIMARY KEY; se a calculadora mudar o tipo, a ordenação não estoura.
        conexao = sqlite3.connect(":memory:")
        conexao.executescript(
            ESQUEMA.replace("CLTR_ID INTEGER PRIMARY KEY", "CLTR_ID TEXT PRIMARY KEY")
            + "UPDATE CLASSIFICACAO_TRIBUTARIA SET CLTR_ID = 'x1' WHERE CLTR_ID = '1';"
        )
        with pytest.raises(ex.ErroExtracao, match="id não numérico"):
            ex.extrair(conexao)

    def test_mesmo_codigo_e_inicio_duas_vezes(self, tmp_path: Path) -> None:
        # Duas versões do mesmo código com o mesmo início: o catálogo não teria como escolher.
        raiz = _calculadora(
            tmp_path / "calc",
            {
                "V2__dup.sql": (
                    "INSERT INTO CLASSIFICACAO_TRIBUTARIA VALUES "
                    "(7, '000001', 'Duplicada', 1, 'Padrão', 'NBS', '2026-01-01', NULL, NULL);"
                )
            },
        )
        conexao, _ = ex.reconstruir(raiz)
        with pytest.raises(ex.ErroExtracao, match=r"000001.*2026-01-01.*mais de uma"):
            ex.extrair(conexao)


class TestProcedencia:
    def test_versao_vem_do_projeto_e_nao_do_parent(self, calculadora: Path) -> None:
        assert ex._versao(calculadora) == "1.7.3"

    def test_pom_ausente_ou_sem_versao(self, tmp_path: Path) -> None:
        with pytest.raises(ex.ErroExtracao, match=r"pom\.xml não encontrado"):
            ex._versao(tmp_path)
        (tmp_path / "pom.xml").write_text(
            '<project xmlns="http://maven.apache.org/POM/4.0.0"><version> </version></project>',
            encoding="utf-8",
        )
        with pytest.raises(ex.ErroExtracao, match="sem <version>"):
            ex._versao(tmp_path)

    def test_pom_ilegivel_vira_erro_de_extracao(self, tmp_path: Path) -> None:
        (tmp_path / "pom.xml").write_text("<project><version>1.0", encoding="utf-8")
        with pytest.raises(ex.ErroExtracao, match=r"pom\.xml ilegível"):
            ex._versao(tmp_path)

    @pytest.mark.parametrize("versao", ["${revision}", "1.7.3-${sha1}", "@project.version@"])
    def test_versao_nao_resolvida_e_recusada(self, tmp_path: Path, versao: str) -> None:
        (tmp_path / "pom.xml").write_text(
            f'<project xmlns="http://maven.apache.org/POM/4.0.0"><version>{versao}</version></project>',
            encoding="utf-8",
        )
        with pytest.raises(ex.ErroExtracao, match="versão não resolvida"):
            ex._versao(tmp_path)

    def test_git_ausente_vira_erro_de_extracao(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _sem_git(*_args: object, **_kwargs: object) -> None:
            raise FileNotFoundError("git")

        monkeypatch.setattr(ex.subprocess, "run", _sem_git)
        with pytest.raises(ex.ErroExtracao, match="git indisponível"):
            ex._commit(tmp_path)

    def test_procedencia_sem_migracao_recusa(self, calculadora: Path) -> None:
        with pytest.raises(ex.ErroExtracao, match="nenhuma migração"):
            ex.procedencia(calculadora, [])

    def test_commit_de_um_clone_git(self) -> None:
        commit = ex._commit(RAIZ_PROJETO)
        assert len(commit) == 40 and all(c in "0123456789abcdef" for c in commit)

    def test_pasta_sem_git_recusa(self, tmp_path: Path) -> None:
        with pytest.raises(ex.ErroExtracao, match="commit"):
            ex._commit(tmp_path)


@pytest.mark.usefixtures("commit_fixo")
class TestPrincipal:
    def test_grava_catalogo_com_procedencia(self, calculadora: Path, tmp_path: Path) -> None:
        destino = tmp_path / "saida" / "catalogo.json"
        assert ex.principal(["x", str(calculadora), str(destino)]) == 0

        conteudo = json.loads(destino.read_text(encoding="utf-8"))
        assert conteudo["procedencia"] == {
            "repositorio": "https://github.com/ReceitaFederal/calculadora-rtc-regime-regular",
            "licenca": "MIT",
            "commit": COMMIT_FALSO,
            "versao": "1.7.3",
            "arquivo_base": "flyway/sql/criacao/B0001__sistema_tributario_completo.sql",
            "migracoes_aplicadas": 4,
            "ultima_migracao": "V12__exclusao.sql",
        }
        assert conteudo["total"] == len(conteudo["classificacoes"]) == 4
        assert conteudo["codigos_distintos"] == 3
        chaves = [(r["codigo"], r["inicio_vigencia"]) for r in conteudo["classificacoes"]]
        assert chaves == sorted(chaves)

    def test_sem_migracoes_nao_grava(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Sem nenhuma V*.sql o resultado seria o B0001 puro — o defeito que este script corrige.
        raiz = _calculadora(tmp_path / "calc", {})
        destino = tmp_path / "c.json"
        assert ex.principal(["x", str(raiz), str(destino)]) == 1
        assert "nenhuma migração" in capsys.readouterr().err
        assert not destino.exists()

    def test_argumentos_errados(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert ex.principal(["x"]) == 2
        assert "Uso" in capsys.readouterr().out

    def test_erro_de_extracao_vira_codigo_1(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert ex.principal(["x", str(tmp_path), str(tmp_path / "c.json")]) == 1
        assert "extração recusada" in capsys.readouterr().err
        assert not (tmp_path / "c.json").exists()

    def test_tabela_vazia_nao_grava(self, tmp_path: Path) -> None:
        raiz = _calculadora(
            tmp_path / "calc", {"V2__limpa.sql": "DELETE FROM CLASSIFICACAO_TRIBUTARIA;"}
        )
        assert ex.principal(["x", str(raiz), str(tmp_path / "c.json")]) == 1
        assert not (tmp_path / "c.json").exists()
