"""Rate limit distribuído e fail-closed com o **Redis real fora do ar** (E9, classe 5).

Já provado em outros módulos: o `Limitador` fecha quando o storage levanta (`test_ratelimit_fail_closed.py`,
com storage dublê), o `ArmazenamentoRedis` compartilha contagem entre instâncias
(`test_ratelimit_redis.py`) e a rota de emissão devolve 503 com uma cota dublê que cai
(`test_cota_emissao.py`).

O que faltava provar — e o que estava errado:

- **a cota de emissão não era distribuída.** `COTA_PADRAO` contava em memória do processo: com N
  réplicas o limite valia N x 120/min, e com o Redis fora a emissão seguia liberada, porque o Redis
  nunca era consultado. Agora a instância padrão conta no Redis;
- ninguém derrubava o Redis **de verdade** (cliente apontando para porta fechada) no app real: aqui o
  middleware e a emissão recusam com 503 em vez de liberar.
"""

from __future__ import annotations

import uuid

import pytest
from app.core.config import Settings
from app.core.cota_emissao import COTA_PADRAO, CotaDeEmissaoExcedida, EmissaoCota
from app.core.ratelimit import ArmazenamentoRedis
from httpx import ASGITransport, AsyncClient

from tests.test_cota_emissao import _pedido

#: Porta 1 em loopback: ninguém escuta; a conexão é recusada na hora (Redis "fora do ar").
REDIS_FORA = "redis://127.0.0.1:1/0"


@pytest.fixture
async def redis_fora(monkeypatch):
    """Cliente Redis do processo passa a apontar para um Redis que não existe."""
    from app.core import redis as modulo

    conf = Settings(environment="test", nfse_adapter="mock", redis_url=REDIS_FORA)
    monkeypatch.setattr(modulo, "get_settings", lambda: conf)
    # O cliente antigo pode estar preso a outro event loop: não fecha, só deixa de ser usado.
    monkeypatch.setattr(modulo, "_redis", None)
    monkeypatch.setattr(modulo, "_loop", None)
    yield
    await modulo.fechar_redis()


class TestCotaDeEmissaoDistribuida:
    def test_instancia_do_processo_conta_no_redis(self) -> None:
        """Mutação que derruba: voltar `COTA_PADRAO` para memória."""
        assert isinstance(COTA_PADRAO.limitador._armazenamento, ArmazenamentoRedis)

    async def test_duas_replicas_dividem_a_mesma_cota(self) -> None:
        """Duas instâncias independentes (duas réplicas da API) somam no mesmo contador."""
        tenant = f"replica-{uuid.uuid4().hex}"
        replica_a = EmissaoCota.padrao(limite=1, armazenamento=ArmazenamentoRedis())
        replica_b = EmissaoCota.padrao(limite=1, armazenamento=ArmazenamentoRedis())

        await replica_a.verificar(tenant)
        with pytest.raises(CotaDeEmissaoExcedida):
            await replica_b.verificar(tenant)

    async def test_emissao_com_redis_fora_recusa_sem_transmitir(
        self, cliente, tenant_pronto, transporte_falso, redis_fora
    ) -> None:
        """A rota usa a cota **padrão** (sem override): Redis fora não pode virar emissão sem freio."""
        chamadas: list[str] = []

        async def registrar(
            *, url: str, corpo: bytes, timeout_s: float
        ) -> bytes:  # pragma: no cover
            chamadas.append(url)
            raise AssertionError("emitiu sem conseguir contar a cota")

        transporte_falso["impl"] = registrar

        resposta = await cliente.post(
            "/v1/nfe/emitir",
            json=_pedido(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "redis-fora-0001"},
        )

        assert resposta.status_code == 503, resposta.text
        assert resposta.json()["codigo"] == "LIMITADOR_INDISPONIVEL"
        assert resposta.headers.get("retry-after") or "repita em" in resposta.json()["detail"]
        assert chamadas == []


class TestMiddlewareNoAppReal:
    async def test_redis_fora_recusa_rota_protegida_com_503(self, monkeypatch, redis_fora) -> None:
        from app.main import criar_app

        conf = Settings(
            environment="test",
            nfse_adapter="mock",
            rate_limit_habilitado=True,
            rate_limit_por_minuto=1000,
        )
        monkeypatch.setattr("app.main.get_settings", lambda: conf)
        app = criar_app()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
            protegida = await http.get(
                "/v1/me", headers={"X-API-Key": f"rl-{uuid.uuid4().hex[:16]}"}
            )
            anonima = await http.get("/v1/erros")
            saude = await http.get("/health/live")

        for resposta in (protegida, anonima):
            assert resposta.status_code == 503, resposta.text
            assert resposta.headers["retry-after"]
            assert "indisponível" in resposta.json()["title"]
        # Saúde continua respondendo: o orquestrador precisa ver o processo vivo.
        assert saude.status_code == 200
