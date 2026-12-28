"""Testes de healthcheck e metadados.

`/health/live` não toca dependência: prova que o processo responde.
`/health` exige banco e Redis: prova que o serviço pode trabalhar.
"""

from __future__ import annotations

import re
import secrets

import pytest
from app.core.config import get_settings
from app.core.redis import fechar_redis, ping_redis


class TestLiveness:
    async def test_live_responde_200(self, cliente) -> None:
        resposta = await cliente.get("/health/live")
        assert resposta.status_code == 200
        corpo = resposta.json()
        assert corpo["status"] == "ok"
        assert corpo["versao"]

    async def test_request_id_no_cabecalho(self, cliente) -> None:
        resposta = await cliente.get("/health/live")
        assert resposta.headers.get("X-Request-ID")

    async def test_request_id_do_cliente_e_preservado(self, cliente) -> None:
        resposta = await cliente.get("/health/live", headers={"X-Request-ID": "abc123"})
        assert resposta.headers["X-Request-ID"] == "abc123"

    @pytest.mark.parametrize(
        "recebido", ["a" * 129, "tem espaco", "a\tb", '{"json":1}', "<script>", b"\xe9"]
    )
    async def test_request_id_longo_ou_com_outros_caracteres_e_trocado(
        self, cliente, recebido
    ) -> None:
        resposta = await cliente.get("/health/live", headers={"X-Request-ID": recebido})
        assert re.fullmatch("[0-9a-f]{32}", resposta.headers["X-Request-ID"])

    async def test_request_id_no_limite_e_aceito(self, cliente) -> None:
        for aceito in ("a" * 128, "1-67891233-abc/def=:+@._"):
            resposta = await cliente.get("/health/live", headers={"X-Request-ID": aceito})
            assert resposta.headers["X-Request-ID"] == aceito


class TestMetricas:
    """`/metrics` é da operação: aberta só no desenvolvimento, com token em qualquer ambiente que o defina."""

    @pytest.fixture
    def com(self, app_teste):
        def ligar(**campos: str) -> None:
            conf = get_settings().model_copy(update=campos)
            app_teste.dependency_overrides[get_settings] = lambda: conf

        yield ligar
        app_teste.dependency_overrides.pop(get_settings, None)

    @pytest.mark.parametrize(
        ("ambiente", "status"),
        [("development", 200), ("test", 200), ("staging", 404), ("production", 404)],
    )
    async def test_sem_token_so_existe_no_desenvolvimento(
        self, cliente, com, ambiente: str, status: int
    ) -> None:
        com(environment=ambiente)
        resposta = await cliente.get("/metrics")
        assert resposta.status_code == status
        assert ("opennotas_" in resposta.text) is (status == 200)
        assert (await cliente.get("/health/live")).status_code == 200, "a sonda segue aberta"

    @pytest.mark.parametrize("ambiente", ["development", "production"])
    async def test_com_token_so_responde_a_ele(self, cliente, com, ambiente: str) -> None:
        credencial = secrets.token_urlsafe(32)
        com(environment=ambiente, metricas_token=credencial)

        for errado in (None, credencial, "Bearer ", f"Bearer {credencial}x", b"Bearer \xe9"):
            cabecalhos = {} if errado is None else {"Authorization": errado}
            recusada = await cliente.get("/metrics", headers=cabecalhos)
            assert (recusada.status_code, recusada.headers["www-authenticate"]) == (401, "Bearer")
            assert "opennotas_" not in recusada.text

        certa = await cliente.get("/metrics", headers={"Authorization": f"Bearer {credencial}"})
        assert certa.status_code == 200 and "opennotas_worker_batimento" in certa.text


class TestReadiness:
    async def test_health_200_com_dependencias_de_pe(self, cliente) -> None:
        if not await ping_redis():
            await fechar_redis()
            pytest.skip("Redis indisponível; suba com `docker compose up -d redis`")

        resposta = await cliente.get("/health")
        assert resposta.status_code == 200
        corpo = resposta.json()
        assert corpo["status"] == "ok"
        assert corpo["verificacoes"]["database"]["ok"] is True
        assert corpo["verificacoes"]["redis"]["ok"] is True
        assert corpo["uptime_segundos"] >= 0
        # O adaptador NFS-e é observável: sem isso, uma instância com dublê ligado é
        # indistinguível de serviço fiscal real (o dublê imita a resposta de propósito).
        assert corpo["nfse_adapter"] == get_settings().nfse_adapter

    async def test_health_503_quando_banco_cai(self, app_teste, cliente) -> None:
        """Simula banco fora para provar que a readiness reprova, não mente."""
        if not await ping_redis():
            await fechar_redis()
            pytest.skip("Redis indisponível")

        import app.api.v1.health as modulo_health

        original = modulo_health.ping

        async def banco_fora() -> bool:
            return False

        modulo_health.ping = banco_fora  # type: ignore[assignment]
        try:
            resposta = await cliente.get("/health")
        finally:
            modulo_health.ping = original  # type: ignore[assignment]

        assert resposta.status_code == 503
        corpo = resposta.json()
        assert corpo["status"] == "degraded"
        assert corpo["verificacoes"]["database"]["ok"] is False


class TestVersao:
    async def test_version(self, cliente) -> None:
        resposta = await cliente.get("/version")
        assert resposta.status_code == 200
        corpo = resposta.json()
        assert corpo["versao"]
        assert corpo["schema_relatorio"] == "notasbr.relatorio/1"

    async def test_health_sob_v1(self, cliente) -> None:
        resposta = await cliente.get("/v1/health/live")
        assert resposta.status_code == 200


class TestEstadoDoWorker:
    """`/health` reporta o worker; só reprova a readiness se o operador pedir (§49)."""

    async def test_sem_batimento_reporta_sem_derrubar(self, cliente) -> None:
        if not await ping_redis():
            await fechar_redis()
            pytest.skip("Redis indisponível")

        from app.core.redis import obter_redis

        redis = obter_redis()
        await redis.delete("notasbr:worker:heartbeat")

        resposta = await cliente.get("/health")

        # Padrão (`READINESS_EXIGE_WORKER=false`): API continua pronta, worker é reportado.
        assert resposta.status_code == 200
        corpo = resposta.json()
        assert corpo["worker"]["ok"] is False
        assert "sem batimento" in corpo["worker"]["detalhe"]

    async def test_com_batimento_reporta_ok_e_timestamp(self, cliente) -> None:
        if not await ping_redis():
            await fechar_redis()
            pytest.skip("Redis indisponível")

        from app.core.redis import obter_redis

        await obter_redis().set("notasbr:worker:heartbeat", "2026-11-26T22:00:00+00:00", ex=60)

        corpo = (await cliente.get("/health")).json()

        assert corpo["worker"]["ok"] is True
        assert corpo["worker"]["ultimo_batimento"] == "2026-11-26T22:00:00+00:00"

    async def test_flag_liga_a_reprovacao(self, app_teste, cliente) -> None:
        if not await ping_redis():
            await fechar_redis()
            pytest.skip("Redis indisponível")

        from app.core.config import Settings, get_settings
        from app.core.redis import obter_redis

        await obter_redis().delete("notasbr:worker:heartbeat")
        app_teste.dependency_overrides[get_settings] = lambda: Settings(
            environment="test", readiness_exige_worker=True
        )
        try:
            resposta = await cliente.get("/health")
        finally:
            app_teste.dependency_overrides.clear()

        assert resposta.status_code == 503
        assert resposta.json()["status"] == "degraded"
        # A causa é o worker, não banco nem Redis.
        assert resposta.json()["verificacoes"]["database"]["ok"] is True
        assert resposta.json()["worker"]["ok"] is False
