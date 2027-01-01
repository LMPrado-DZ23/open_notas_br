"""A suíte do CI em partes paralelas: divisão determinística, nenhum teste de fora e o mesmo piso de cobertura.

`scripts/shards_ci.py` divide os `tests/test_*.py` e, no job final, confere que a soma dos JUnit das partes é a coleta
da suíte inteira. O workflow é conferido aqui para que a divisão não perca gate: lint, tipos, segurança e os `--check`
continuam, cada job tem teto de tempo, e o job "Testes e lint" (o check exigido) combina a cobertura e reprova quando
qualquer parte falha.
"""

from __future__ import annotations

from fnmatch import fnmatch
from pathlib import Path

import pytest
import yaml
from scripts import shards_ci

RAIZ = Path(__file__).resolve().parents[1]
WORKFLOW = RAIZ / ".github" / "workflows" / "ci.yml"


@pytest.fixture(scope="module")
def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _comandos(job: dict) -> str:
    return "\n".join(str(passo.get("run", "")) for passo in job["steps"])


# ---------------------------------------------------------------------------------------------
# Divisão
# ---------------------------------------------------------------------------------------------
class TestDivisao:
    def test_maior_primeiro_para_a_parte_mais_leve(self) -> None:
        pesos = {
            "tests/test_a.py": 10,
            "tests/test_b.py": 7,
            "tests/test_c.py": 5,
            "tests/test_d.py": 4,
        }
        # a (10) -> 1; b (7) -> 2; c (5) -> 2, que tinha 7; d (4) -> 1, que tinha 10 contra 12.
        assert shards_ci.dividir(pesos, 2) == [
            ["tests/test_a.py", "tests/test_d.py"],
            ["tests/test_b.py", "tests/test_c.py"],
        ]

    def test_empate_de_peso_pela_ordem_do_nome_e_de_parte_pelo_menor_indice(self) -> None:
        pesos = {"tests/test_z.py": 3, "tests/test_m.py": 3, "tests/test_a.py": 3}
        assert shards_ci.dividir(pesos, 2) == [
            ["tests/test_a.py", "tests/test_z.py"],
            ["tests/test_m.py"],
        ]

    def test_cada_parte_sai_em_ordem_de_nome(self) -> None:
        pesos = {"tests/test_b.py": 1, "tests/test_a.py": 9, "tests/test_c.py": 5}
        assert shards_ci.dividir(pesos, 1) == [
            ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]
        ]

    def test_mais_partes_que_arquivos_deixa_parte_vazia(self) -> None:
        assert shards_ci.dividir({"tests/test_a.py": 1}, 3) == [["tests/test_a.py"], [], []]

    def test_zero_partes_e_recusado(self) -> None:
        with pytest.raises(ValueError, match="pelo menos 1"):
            shards_ci.dividir({"tests/test_a.py": 1}, 0)

    def test_peso_e_o_numero_de_linhas_qualquer_que_seja_o_fim_de_linha(
        self, tmp_path: Path
    ) -> None:
        lf, crlf = tmp_path / "lf.py", tmp_path / "crlf.py"
        lf.write_bytes(b"a\nb\nc\n")
        crlf.write_bytes(b"a\r\nb\r\nc\r\n")
        assert shards_ci.peso(lf) == shards_ci.peso(crlf) == 3

    def test_plano_da_arvore_real_cobre_todos_os_arquivos_uma_vez(self) -> None:
        arquivos = shards_ci.arquivos_de_teste()
        divisao = shards_ci.plano(8)
        planejados = [a for parte in divisao for a in parte]
        assert sorted(planejados) == arquivos
        assert len(planejados) == len(set(planejados))
        assert all(parte for parte in divisao)
        assert "tests/test_ci_partes.py" in arquivos
        assert shards_ci.plano(8) == divisao, "a mesma árvore dá a mesma divisão"

    def test_so_os_test_de_tests_em_ordem(self, tmp_path: Path) -> None:
        (tmp_path / "tests").mkdir()
        for nome in ("test_b.py", "test_a.py", "conftest.py", "apoio.py"):
            (tmp_path / "tests" / nome).write_text("x = 1\n", encoding="utf-8")
        assert shards_ci.arquivos_de_teste(tmp_path) == ["tests/test_a.py", "tests/test_b.py"]
        assert shards_ci.plano(2, tmp_path) == [["tests/test_a.py"], ["tests/test_b.py"]]


# ---------------------------------------------------------------------------------------------
# Conferência: a soma das partes é a suíte
# ---------------------------------------------------------------------------------------------
DIVISAO = [["tests/test_a.py", "tests/test_b.py"], ["tests/test_c.py"]]
COLETADO = {"tests/test_a.py": 3, "tests/test_b.py": 2, "tests/test_c.py": 4}


class TestConferencia:
    def test_tudo_confere(self) -> None:
        assert shards_ci.conferir(DIVISAO, COLETADO, {1: 5, 2: 4}) == []

    def test_parte_com_teste_a_menos(self) -> None:
        assert shards_ci.conferir(DIVISAO, COLETADO, {1: 4, 2: 4}) == [
            "parte 1: 4 testes no JUnit, 5 coletados",
            "total: 8 testes nas partes, 9 na suíte",
        ]

    def test_parte_sem_junit(self) -> None:
        assert shards_ci.conferir(DIVISAO, COLETADO, {1: 5}) == [
            "parte 2: sem JUnit",
            "total: 5 testes nas partes, 9 na suíte",
        ]

    def test_arquivo_coletado_fora_das_partes(self) -> None:
        coletado = {**COLETADO, "tests/test_d.py": 1}
        assert shards_ci.conferir(DIVISAO, coletado, {1: 5, 2: 4}) == [
            "arquivo coletado fora de todas as partes: ['tests/test_d.py']",
            "total: 9 testes nas partes, 10 na suíte",
        ]

    def test_arquivo_em_duas_partes(self) -> None:
        divisao = [["tests/test_a.py", "tests/test_b.py"], ["tests/test_b.py", "tests/test_c.py"]]
        assert shards_ci.conferir(divisao, COLETADO, {1: 5, 2: 6}) == [
            "arquivo em mais de uma parte: ['tests/test_b.py']",
            "total: 11 testes nas partes, 9 na suíte",
        ]

    def test_junit_de_parte_que_nao_existe(self) -> None:
        assert shards_ci.conferir(DIVISAO, COLETADO, {1: 5, 2: 4, 3: 0}) == [
            "JUnit de parte que não existe: [3]"
        ]

    def test_arquivo_planejado_sem_teste_coletado_conta_zero(self) -> None:
        divisao = [
            ["tests/test_a.py", "tests/test_vazio.py"],
            ["tests/test_b.py", "tests/test_c.py"],
        ]
        assert shards_ci.conferir(divisao, COLETADO, {1: 3, 2: 6}) == []

    def test_contagem_da_coleta_por_arquivo(self) -> None:
        saida = (
            "tests/test_a.py: 3\n  tests/test_b.py: 12  \n\n12 tests collected in 1.0s\nlixo: 4\n"
        )
        assert shards_ci.contagem_coletada(saida) == {"tests/test_a.py": 3, "tests/test_b.py": 12}

    def test_junit_do_pytest_com_e_sem_testsuites(self, tmp_path: Path) -> None:
        com = tmp_path / "parte-1" / "junit-parte-1.xml"
        com.parent.mkdir()
        com.write_text(
            '<testsuites><testsuite tests="7" skipped="1"/><testsuite tests="2"/></testsuites>',
            encoding="utf-8",
        )
        sem = tmp_path / "parte-2" / "junit-parte-2.xml"
        sem.parent.mkdir()
        sem.write_text('<testsuite tests="4"/>', encoding="utf-8")
        (tmp_path / "parte-2" / "junit-parte-x.xml").write_text(
            '<testsuite tests="99"/>', encoding="utf-8"
        )
        assert shards_ci.testes_no_junit(com) == 9
        assert shards_ci.junits(tmp_path) == {1: 9, 2: 4}

    def test_conferir_pela_linha_de_comando(self, tmp_path: Path, monkeypatch, capsys) -> None:
        monkeypatch.setattr(shards_ci, "plano", lambda partes: DIVISAO)
        monkeypatch.setattr(shards_ci, "coletar", lambda: COLETADO)
        (tmp_path / "junit-parte-1.xml").write_text('<testsuite tests="5"/>', encoding="utf-8")
        (tmp_path / "junit-parte-2.xml").write_text('<testsuite tests="4"/>', encoding="utf-8")
        assert shards_ci.main(["--partes", "2", "--conferir", str(tmp_path)]) == 0
        assert "total: 9 nas partes, 9 na suíte" in capsys.readouterr().out
        (tmp_path / "junit-parte-2.xml").write_text('<testsuite tests="3"/>', encoding="utf-8")
        assert shards_ci.main(["--partes", "2", "--conferir", str(tmp_path)]) == 1
        assert "REPROVADO: parte 2: 3 testes no JUnit, 4 coletados" in capsys.readouterr().err

    def test_parte_pela_linha_de_comando(self, monkeypatch, capsys) -> None:
        monkeypatch.setattr(shards_ci, "plano", lambda partes: DIVISAO)
        assert shards_ci.main(["--partes", "2", "--parte", "1"]) == 0
        assert capsys.readouterr().out.split() == ["tests/test_a.py", "tests/test_b.py"]
        for fora in ("0", "3"):
            with pytest.raises(SystemExit):
                shards_ci.main(["--partes", "2", "--parte", fora])


# ---------------------------------------------------------------------------------------------
# Workflow: nenhum gate a menos
# ---------------------------------------------------------------------------------------------
class TestWorkflow:
    def test_todo_job_tem_teto_de_tempo(self, workflow: dict) -> None:
        sem_teto = [nome for nome, job in workflow["jobs"].items() if "timeout-minutes" not in job]
        assert sem_teto == []
        assert all(0 < job["timeout-minutes"] < 360 for job in workflow["jobs"].values())

    def test_matriz_vai_de_1_ao_numero_de_partes(self, workflow: dict) -> None:
        partes = int(workflow["env"]["PARTES"])
        job = workflow["jobs"]["testes"]
        assert job["strategy"]["matrix"]["parte"] == list(range(1, partes + 1))
        assert job["strategy"]["fail-fast"] is False
        assert job["name"] == f"Testes (parte ${{{{ matrix.parte }}}} de {partes})"

    def test_cada_parte_roda_a_sua_lista_com_cobertura_e_junit(self, workflow: dict) -> None:
        job = workflow["jobs"]["testes"]
        comandos = _comandos(job)
        assert 'scripts.shards_ci --partes "$PARTES" --parte "${{ matrix.parte }}"' in comandos
        assert "coverage run -p -m pytest" in comandos
        assert '--junitxml="junit-parte-${{ matrix.parte }}.xml"' in comandos
        assert "--no-cov" not in comandos and "-k " not in comandos and "--deselect" not in comandos
        envio = next(
            p for p in job["steps"] if p.get("name") == "Guardar cobertura e JUnit da parte"
        )
        assert envio["with"]["include-hidden-files"] is True
        assert envio["with"]["if-no-files-found"] == "error"
        # O que a suíte precisa para não pular nem reprovar por falta de ferramenta.
        assert "scripts.oraculo_danfse_oficial" in comandos
        assert "postgresql-client-16" in comandos
        assert "npm ci --prefix clients/typescript" in comandos
        assert {"postgres", "redis"} <= set(job["services"])

    def test_parte_que_falha_guarda_o_junit_sem_entrar_na_soma(self, workflow: dict) -> None:
        passos = workflow["jobs"]["testes"]["steps"]
        nomes = [p.get("name") for p in passos]
        normal = passos[nomes.index("Guardar cobertura e JUnit da parte")]
        falha = passos[nomes.index("Guardar o JUnit da parte que falhou")]
        assert nomes.index("Testes da parte (com cobertura de linha e ramo)") < passos.index(falha)
        assert "if" not in normal and falha["if"] == "failure()"
        assert falha["uses"] == normal["uses"]
        assert falha["with"] == {
            "name": "junit-falha-${{ matrix.parte }}-${{ github.run_attempt }}",
            "path": "junit-parte-${{ matrix.parte }}.xml",
            "if-no-files-found": "ignore",
            "retention-days": 7,
        }
        final = _comandos(workflow["jobs"]["testes-e-lint"])
        assert '--pattern "parte-*"' in final
        assert not fnmatch(falha["with"]["name"], "parte-*")

    def test_job_dos_testes_nao_recebe_segredo(self, workflow: dict) -> None:
        """O JUnit guarda o log e os valores do teste que falhou, e o artefato não passa pela máscara do log do GitHub."""
        job = str(workflow["jobs"]["testes"]) + str(workflow["env"])
        assert "secrets." not in job and "secrets[" not in job and "github.token" not in job

    def test_job_final_e_o_check_exigido_e_reprova_parte_que_falhou(self, workflow: dict) -> None:
        job = workflow["jobs"]["testes-e-lint"]
        assert job["name"] == "Testes e lint"
        assert set(job["needs"]) == {"checagens", "testes"}
        assert job["if"] == "always()", "check exigido pulado conta como aprovado"
        primeiro = job["steps"][0]["run"]
        assert 'test "${{ needs.checagens.result }}" = success' in primeiro
        assert 'test "${{ needs.testes.result }}" = success' in primeiro
        comandos = _comandos(job)
        assert 'scripts.shards_ci --partes "$PARTES" --conferir partes' in comandos
        assert "coverage combine partes/parte-*" in comandos
        assert "coverage report" in comandos
        assert job["permissions"] == {"contents": "read", "actions": "read"}

    def test_piso_de_cobertura_continua_100_com_ramo(self) -> None:
        texto = (RAIZ / "pyproject.toml").read_text(encoding="utf-8")
        assert "\nfail_under = 100\n" in texto
        assert "\nbranch = true\n" in texto

    def test_nenhuma_checagem_saiu(self, workflow: dict) -> None:
        comandos = _comandos(workflow["jobs"]["checagens"])
        for comando in (
            "ruff check .",
            "ruff format --check .",
            "mypy app src",
            "python -m scripts.verificar_segredos",
            "python -m bandit -r app src -ll -q",
            "python -m pip_audit",
            "python -m cyclonedx_py",
            "python -m pip check",
            "python -m scripts.gerar_manifesto_xsd --check",
            "python -m scripts.check_cnae_manifest",
            "npm run typecheck --prefix clients/typescript",
            "python -m scripts.gerar_sdk_rotas --check",
            "python -m scripts.gerar_estado --check",
            "python -m scripts.gerar_cobertura --check",
            "python -m scripts.gerar_mutacao --check",
            "python -m scripts.gerar_mapa_onb --check",
            "pytest tests/test_propriedade_*.py",
            "alembic check",
        ):
            assert comando in comandos, comando
        checkout = workflow["jobs"]["checagens"]["steps"][0]
        assert checkout["with"]["fetch-depth"] == 0, "gerar_estado --check precisa do histórico"

    def test_imagens_de_servico_vem_do_espelho_do_google(self, workflow: dict) -> None:
        """PR #242: o `public.ecr.aws` limita o pull anônimo e recusou o PostgreSQL de dois jobs ao mesmo tempo.
        Os serviços saem do `mirror.gcr.io`, como o resto do workflow; nem Amazon nem Docker Hub direto."""
        imagens = {
            (nome_job, nome_servico): servico["image"]
            for nome_job, job in workflow["jobs"].items()
            for nome_servico, servico in job.get("services", {}).items()
        }
        assert {servico for _, servico in imagens} == {"postgres", "redis"}
        assert len(imagens) == 6, imagens
        assert all(imagem.startswith("mirror.gcr.io/library/") for imagem in imagens.values()), (
            imagens
        )
        sem_comentarios = [
            linha
            for linha in WORKFLOW.read_text(encoding="utf-8").splitlines()
            if not linha.lstrip().startswith("#")
        ]
        assert not [linha for linha in sem_comentarios if "public.ecr.aws" in linha]

    def test_os_dois_checks_exigidos_continuam_com_o_mesmo_nome(self, workflow: dict) -> None:
        from scripts.merge_seguro import EXIGIDOS

        nomes = {job["name"] for job in workflow["jobs"].values()}
        assert set(EXIGIDOS) <= nomes
