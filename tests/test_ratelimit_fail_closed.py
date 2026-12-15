"""Rate limit: os dois modos quando o storage do limitador cai.

O padrão continua **fail-open** — em sistema fiscal, recusar emissão legítima porque o Redis piscou é pior
que atender acima da cota por segundos. O modo `RATE_LIMIT_FAIL_CLOSED=true` inverte a escolha para quem
opera exposto, e precisa ser distinguível no corpo: 503 é "limitador fora", 429 é "cota estourada".
"""

from __future__ import annotations

import pytest
from app.core.config import Settings
from app.core.middleware_ratelimit import MiddlewareRateLimit
from app.core.ratelimit import ArmazenamentoMemoria
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


class ArmazenamentoQuebrado:
    """Simula o Redis fora: qualquer operação levanta."""

    async def incrementar(self, chave: str, ttl_s: int) -> int:
        raise ConnectionError("storage do limitador fora")

    async def consultar(self, chave: str) -> int:
        raise ConnectionError("storage do limitador fora")


def _app(*, fail_closed: bool, limite: int, armazenamento: object) -> FastAPI:
    app = FastAPI()
    app.add_middleware(
        MiddlewareRateLimit,
        settings=Settings(
            environment="test",
            rate_limit_habilitado=True,
            rate_limit_por_minuto=limite,
            rate_limit_fail_closed=fail_closed,
        ),
        armazenamento=armazenamento,
    )

    @app.get("/recurso")
    async def recurso() -> dict[str, bool]:  # pragma: no cover - corpo irrelevante
        return {"ok": True}

    return app


async def _chamar(app: FastAPI, vezes: int = 1) -> list[int]:
    transporte = ASGITransport(app=app)
    async with AsyncClient(transport=transporte, base_url="http://test") as http:
        return [(await http.get("/recurso")).status_code for _ in range(vezes)]


@pytest.mark.asyncio
async def test_padrao_da_configuracao_e_fail_closed() -> None:
    """C2/F1: storage fora não pode ser passe livre. Mutação que derruba: default voltar a False."""
    assert Settings().rate_limit_fail_closed is True


async def test_modo_aberto_e_permitido_quando_configurado() -> None:
    """A opção continua existindo, mas deixou de ser o padrão: quem quiser, liga explicitamente."""
    codigos = await _chamar(
        _app(fail_closed=False, limite=10, armazenamento=ArmazenamentoQuebrado())
    )
    assert codigos == [200]


@pytest.mark.asyncio
async def test_fail_closed_recusa_com_503_e_distingue_de_cota() -> None:
    """Mutação que derruba: devolver 429 aqui (mistura "sem cota" com "sem limitador")."""
    app = _app(fail_closed=True, limite=10, armazenamento=ArmazenamentoQuebrado())
    transporte = ASGITransport(app=app)
    async with AsyncClient(transport=transporte, base_url="http://test") as http:
        resposta = await http.get("/recurso")

    assert resposta.status_code == 503
    assert resposta.headers["content-type"].startswith("application/problem+json")
    assert resposta.headers["Retry-After"].isdigit()
    corpo = resposta.json()
    assert corpo["type"].endswith("/rate-limit-indisponivel")
    assert "fail-closed" in corpo["detail"]


@pytest.mark.asyncio
async def test_cota_estourada_continua_429_com_storage_saudavel() -> None:
    """Regressão: o modo novo não pode transformar cota estourada em 503."""
    codigos = await _chamar(
        _app(fail_closed=True, limite=1, armazenamento=ArmazenamentoMemoria()), vezes=2
    )
    assert codigos == [200, 429]


@pytest.mark.asyncio
async def test_fail_closed_nao_afeta_rota_isenta() -> None:
    """`/health` responde mesmo com o limitador fora: readiness não pode depender da cota."""
    app = _app(fail_closed=True, limite=1, armazenamento=ArmazenamentoQuebrado())

    @app.get("/health")
    async def health() -> dict[str, str]:  # pragma: no cover - rota isenta
        return {"status": "ok"}

    transporte = ASGITransport(app=app)
    async with AsyncClient(transport=transporte, base_url="http://test") as http:
        assert (await http.get("/health")).status_code == 200
