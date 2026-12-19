"""Smoke da imagem (`scripts/smoke_imagem.py`): a lógica que decide "passou" é testada sem Docker.

O smoke de verdade (build, migração do banco vazio, `/health`) roda no CI e à mão; aqui se prova o que decide o
resultado, com controles negativos: um `/health` degradado, uma arquitetura trocada ou um banco que não está
vazio **reprovam**. Também se confere que o workflow constrói as duas arquiteturas e roda o smoke nelas.

Não prova: que o build funciona (isso é o job do CI).
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

import pytest
import yaml
from scripts import smoke_imagem as smoke

RAIZ = Path(__file__).resolve().parent.parent
SAUDE_OK = {
    "status": "ok",
    "nfse_adapter": "mock",
    "verificacoes": {"database": {"ok": True}, "redis": {"ok": True}},
}


class TestDecisoes:
    def test_health_pronto_nao_tem_erro(self) -> None:
        assert smoke.erros_do_health(200, SAUDE_OK) == []

    @pytest.mark.parametrize(
        ("status", "corpo", "trecho"),
        [
            (503, SAUDE_OK, "respondeu 503"),
            (200, {**SAUDE_OK, "status": "degraded"}, "status='degraded'"),
            (
                200,
                {**SAUDE_OK, "verificacoes": {"database": {"ok": False}, "redis": {"ok": True}}},
                "database não está ok",
            ),
            (200, {**SAUDE_OK, "verificacoes": {"database": {"ok": True}}}, "redis não está ok"),
            (200, {**SAUDE_OK, "nfse_adapter": "sefin"}, "nunca roda com adaptador real"),
        ],
    )
    def test_health_com_problema_reprova(self, status: int, corpo: dict, trecho: str) -> None:
        erros = smoke.erros_do_health(status, corpo)

        assert any(trecho in e for e in erros), erros

    def test_metricas_precisam_das_series_de_requisicao_e_do_worker(self) -> None:
        completo = "opennotas_http_requisicoes_total 1\nopennotas_worker_batimento 0\n"

        assert smoke.erros_das_metricas(completo) == []
        assert smoke.erros_das_metricas("") == [
            "/metrics sem a série opennotas_http_requisicoes_total",
            "/metrics sem a série opennotas_worker_batimento",
        ]

    def test_arquitetura_por_plataforma(self) -> None:
        assert smoke.arquitetura_esperada("linux/arm64") == ("arm64", "aarch64")
        assert smoke.arquitetura_esperada("linux/amd64") == ("amd64", "x86_64")
        assert smoke.arquitetura_esperada(None) == ("amd64", "x86_64")
        assert smoke.arquitetura_esperada(None, "arm64") == ("arm64", "aarch64")
        with pytest.raises(smoke.FalhaDoSmoke, match="sem mapeamento"):
            smoke.arquitetura_esperada("linux/riscv64")

    def test_url_do_banco_no_container_troca_host_e_banco_e_exige_asyncpg(self) -> None:
        url = smoke.url_do_banco_no_container(
            "postgresql://notasbr:segredo@127.0.0.1:55972/notasbr",
            "smoke_ab12",
            "host.docker.internal",
        )
        assert url == "postgresql+asyncpg://notasbr:segredo@host.docker.internal:55972/smoke_ab12"

        mantido = smoke.url_do_banco_no_container(
            "postgresql+asyncpg://u:p@db:5432/x", "smoke_cd34", None
        )
        assert mantido == "postgresql+asyncpg://u:p@db:5432/smoke_cd34"

    def test_esperar_devolve_verdadeiro_ao_cumprir_e_falso_no_prazo(self, monkeypatch) -> None:
        monkeypatch.setattr(smoke.time, "sleep", lambda _s: None)
        tentativas = iter([False, False, True])
        assert smoke.esperar(lambda: next(tentativas), limite_s=60) is True

        relogio = iter([0.0, 1.0, 2.0, 99.0])
        monkeypatch.setattr(smoke.time, "monotonic", lambda: next(relogio))
        assert smoke.esperar(lambda: False, limite_s=5) is False


class TestComandoDocker:
    CONFIG = smoke.Config(
        imagem="open-notas-br:ci",
        admin_url="postgresql://u:p@h/x",
        redis_url="redis://h:6379/0",
    )

    def test_migracao_roda_com_ambiente_de_teste_e_adaptador_mock_e_sai_ao_terminar(self) -> None:
        comando = smoke.comando_run(
            self.CONFIG,
            banco_url="postgresql+asyncpg://u:p@h/smoke_x",
            argumentos=["alembic", "upgrade", "head"],
        )

        assert comando[:4] == ["docker", "run", "--rm", "--network"]
        assert "ENVIRONMENT=test" in comando and "NFSE_ADAPTER=mock" in comando
        assert "DATABASE_URL=postgresql+asyncpg://u:p@h/smoke_x" in comando
        assert comando[-4:] == ["open-notas-br:ci", "alembic", "upgrade", "head"]
        assert "-p" not in comando and "-d" not in comando

    def test_api_em_bridge_publica_so_no_loopback_e_em_plataforma_pedida(self) -> None:
        config = smoke.Config(
            imagem="i", admin_url="postgresql://u:p@h/x", redis_url="r", rede="bridge",
            plataforma="linux/arm64", porta=18080,
        )  # fmt: skip
        comando = smoke.comando_run(config, banco_url="b", argumentos=[], nome="api")

        assert comando[comando.index("--platform") + 1] == "linux/arm64"
        assert comando[comando.index("-p") + 1] == "127.0.0.1:18080:8080"
        assert comando[comando.index("--name") + 1] == "api"
        assert "-d" in comando

    def test_api_em_rede_host_nao_publica_porta(self) -> None:
        comando = smoke.comando_run(self.CONFIG, banco_url="b", argumentos=[], nome="api")

        assert "-p" not in comando


class TestEfeitos:
    def test_docker_com_falha_vira_erro_legivel_ou_e_tolerado(self, monkeypatch) -> None:
        def falha(*_a, **_k):
            return subprocess.CompletedProcess([], 125, "", "imagem inexistente")

        monkeypatch.setattr(smoke.subprocess, "run", falha)
        with pytest.raises(smoke.FalhaDoSmoke, match="imagem inexistente"):
            smoke._docker(["docker", "run", "x"])
        assert smoke._docker(["docker", "rm", "x"], tolerar=True) == ""

    def test_http_devolve_status_cabecalhos_e_corpo_ou_zero_sem_servidor(self) -> None:
        import http.server
        import threading

        class Manipulador(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                codigo = 503 if self.path == "/quebrado" else 200
                self.send_response(codigo)
                self.send_header("X-Request-ID", "abc")
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, *_args) -> None:
                pass

        servidor = http.server.HTTPServer(("127.0.0.1", 0), Manipulador)
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        porta = servidor.server_address[1]
        try:
            assert smoke._http(f"http://127.0.0.1:{porta}/x")[0::2] == (200, '{"ok": true}')
            assert smoke._http(f"http://127.0.0.1:{porta}/x")[1]["X-Request-ID"] == "abc"
            assert smoke._http(f"http://127.0.0.1:{porta}/quebrado")[0] == 503
        finally:
            servidor.shutdown()
            servidor.server_close()
        assert smoke._http(f"http://127.0.0.1:{porta}/x") == (0, {}, "")

    @staticmethod
    def _servidor(respostas):
        """Servidor local que, a cada GET, executa a próxima entrada de `respostas`: (atraso em s, status, corpo)."""
        import http.server
        import threading

        fila = list(respostas)

        class Manipulador(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                atraso, codigo, corpo = fila.pop(0) if len(fila) > 1 else fila[0]
                time.sleep(atraso)
                try:
                    self.send_response(codigo)
                    self.end_headers()
                    self.wfile.write(corpo.encode())
                except OSError:
                    pass  # o cliente desistiu (tempo esgotado)

            def log_message(self, *_args) -> None:
                pass

        servidor = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Manipulador)
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        return servidor, f"http://127.0.0.1:{servidor.server_address[1]}/metrics"

    def test_metrics_lento_na_primeira_chamada_passa_na_segunda(self) -> None:
        """#238: a arm64 sob QEMU estourou o teto da primeira chamada; a nova tentativa dentro do prazo resolve."""
        series = "opennotas_http_requisicoes_total 1\nopennotas_worker_batimento 1\n"
        servidor, url = self._servidor([(1.5, 200, series), (0, 200, series)])
        try:
            resposta, erros = smoke.aguardar_resposta(
                url, smoke.conferir_metricas, limite_s=20, timeout_s=0.5, intervalo_s=0.05
            )
        finally:
            servidor.shutdown()
            servidor.server_close()
        assert erros == []
        assert resposta.status == 200

    def test_metrics_sem_a_serie_falha_dizendo_qual_falta(self) -> None:
        servidor, url = self._servidor([(0, 200, "opennotas_http_requisicoes_total 1\n")])
        try:
            _, erros = smoke.aguardar_resposta(
                url, smoke.conferir_metricas, limite_s=0.3, timeout_s=2, intervalo_s=0.05
            )
        finally:
            servidor.shutdown()
            servidor.server_close()
        assert erros == ["/metrics sem a série opennotas_worker_batimento"]

    def test_falha_diz_tempo_esgotado_ou_status_http_e_nao_zero(self) -> None:
        servidor, url = self._servidor([(1.0, 200, "")])
        try:
            _, erros = smoke.aguardar_resposta(
                url, smoke.conferir_metricas, limite_s=0.2, timeout_s=0.3, intervalo_s=0.05
            )
        finally:
            servidor.shutdown()
            servidor.server_close()
        assert erros == ["/metrics tempo esgotado (0.3s por chamada)"]
        servidor, url = self._servidor([(0, 503, "")])
        try:
            _, erros = smoke.aguardar_resposta(
                url, smoke.conferir_metricas, limite_s=0.2, timeout_s=2, intervalo_s=0.05
            )
        finally:
            servidor.shutdown()
            servidor.server_close()
        assert erros == ["/metrics respondeu HTTP 503"]
        import socket

        with socket.socket() as livre:  # porta que acabou de ficar livre: ninguém escuta nela
            livre.bind(("127.0.0.1", 0))
            porta = livre.getsockname()[1]
        assert smoke._pedir(f"http://127.0.0.1:{porta}/metrics", timeout_s=5).falha.startswith(
            "sem resposta ("
        )

    def test_health_e_version_dizem_o_motivo(self) -> None:
        R = smoke.RespostaHttp
        assert smoke.conferir_health(R(0, {}, "", "tempo esgotado (30s por chamada)")) == [
            "/health tempo esgotado (30s por chamada)"
        ]
        assert smoke.conferir_health(R(502, {}, "<html>")) == ["/health respondeu 502 sem JSON"]
        assert smoke.conferir_health(R(200, {}, "[]")) == ["/health respondeu 200 sem JSON"]
        ok = {"status": "ok", "verificacoes": {"database": {"ok": True}, "redis": {"ok": True}}}
        assert smoke.conferir_health(R(200, {}, json.dumps(ok))) == smoke.erros_do_health(200, ok)
        assert smoke.conferir_versao(R(200, {}, '{"versao": "1.2.3"}')) == []
        assert smoke.conferir_versao(R(200, {}, "{}")) == ["/version sem o campo versao"]
        assert smoke.conferir_versao(R(200, {}, "[]")) == ["/version sem JSON"]
        assert smoke.conferir_versao(R(200, {}, "x")) == ["/version sem JSON"]
        assert smoke.conferir_versao(R(0, {}, "", "sem resposta (ConnectionRefusedError)")) == [
            "/version sem resposta (ConnectionRefusedError)"
        ]

    def test_passo_registra_e_a_cli_converte_falha_em_codigo_1(self, monkeypatch, capsys) -> None:
        relatorio: list[dict[str, str]] = []
        smoke._passo("arquitetura", "amd64", relatorio)
        assert relatorio == [{"passo": "arquitetura", "resultado": "OK", "detalhe": "amd64"}]

        def reprova(_config):
            raise smoke.FalhaDoSmoke("arquitetura da imagem: 'amd64', esperado 'arm64'")

        monkeypatch.setattr(smoke, "rodar", reprova)
        argumentos = ["--imagem", "i", "--admin-url", "postgresql://u:p@h/x", "--redis-url", "r"]
        assert smoke.main(argumentos) == 1
        assert "esperado 'arm64'" in capsys.readouterr().err

        monkeypatch.setattr(
            smoke, "rodar", lambda _c: [{"passo": "API", "resultado": "OK", "detalhe": "d"}]
        )
        assert smoke.main([*argumentos, "--plataforma", "linux/arm64", "--rede", "bridge"]) == 0
        assert '"imagem": "i"' in capsys.readouterr().out


class TestBancoDescartavel:
    async def test_banco_vazio_conta_tabelas_e_administrar_cria_e_derruba(
        self, banco_teste
    ) -> None:
        from tests import suporte

        nome = f"{smoke.PREFIXO_BANCO}t{abs(hash(banco_teste)) % 10**6}"
        admin = suporte.url_admin()
        await smoke._administrar(admin, f'DROP DATABASE IF EXISTS "{nome}" WITH (FORCE)')
        await smoke._administrar(admin, f'CREATE DATABASE "{nome}"')
        try:
            assert await smoke._banco_vazio(admin, nome) == 0
            assert await smoke._banco_vazio(admin, suporte.nome_banco_teste()) > 10
        finally:
            await smoke._administrar(admin, f'DROP DATABASE "{nome}" WITH (FORCE)')


class TestWorkflowDaImagem:
    """O CI precisa construir e provar as duas arquiteturas, sem publicar nada."""

    @pytest.fixture(scope="class")
    def workflow(self) -> dict:
        return yaml.safe_load(
            (RAIZ / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        )

    @pytest.fixture(scope="class")
    def texto(self) -> str:
        return (RAIZ / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    def test_job_multiarquitetura_cobre_amd64_e_arm64(self, workflow: dict) -> None:
        job = workflow["jobs"]["imagem-docker"]

        plataformas = job["strategy"]["matrix"]["plataforma"]
        assert sorted(plataformas) == ["linux/amd64", "linux/arm64"]
        passos = " ".join(str(p.get("uses", "")) + str(p.get("run", "")) for p in job["steps"])
        assert "docker/setup-qemu-action" in passos
        assert "docker/setup-buildx-action" in passos
        assert "scripts.smoke_imagem" in passos
        assert "--plataforma" in passos

    def test_nenhum_passo_publica_imagem_nem_entra_em_registro(self, texto: str) -> None:
        sem_comentarios = "\n".join(
            linha for linha in texto.splitlines() if not linha.lstrip().startswith("#")
        )

        assert not re.search(
            r"docker/login-action|docker push|--push|push:\s*true|ghcr\.io", sem_comentarios
        )
        assert "docker buildx build" in sem_comentarios or "docker build" in sem_comentarios
