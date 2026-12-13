"""Mede o custo do contador de uso por consumidor (`marcar_consumidor`: um upsert e um commit por requisição).

Reprodutível e sem rede: o app real em processo (ASGI), PostgreSQL de teste (`DATABASE_URL`) limpo pelo mesmo
caminho da suíte, uma rota autenticada barata (`GET /v1/me`). Compara, na mesma execução:

- **com contador**: o caminho de produção;
- **sem contador**: o `registrar_uso` trocado por uma função vazia (o commit, sem nada pendente, continua).

Duas cargas: sequencial (custo por requisição) e concorrente (o contador do dia é **uma linha** por consumidor,
tenant e operação — todas as requisições simultâneas disputam a mesma trava de linha).

Uso: `python -m scripts.medir_contador_uso [--requisicoes 300] [--concorrencia 20]`. Imprime JSON.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time
from collections.abc import Awaitable, Callable
from typing import Any

os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("NFSE_ADAPTER", "mock")
os.environ.setdefault("ADMIN_BOOTSTRAP_ABERTO", "true")
os.environ.setdefault("LOG_LEVEL", "WARNING")


async def _medir(
    chamar: Callable[[], Awaitable[Any]], *, total: int, concorrencia: int
) -> dict[str, float]:
    duracoes: list[float] = []
    semaforo = asyncio.Semaphore(concorrencia)

    async def uma() -> None:
        async with semaforo:
            inicio = time.perf_counter()
            resposta = await chamar()
            duracoes.append((time.perf_counter() - inicio) * 1000)
            if resposta.status_code != 200:
                raise RuntimeError(f"resposta inesperada: {resposta.status_code} {resposta.text}")

    inicio = time.perf_counter()
    await asyncio.gather(*(uma() for _ in range(total)))
    parede = time.perf_counter() - inicio
    ordenadas = sorted(duracoes)
    return {
        "media_ms": round(statistics.fmean(duracoes), 3),
        "p50_ms": round(ordenadas[len(ordenadas) // 2], 3),
        "p95_ms": round(ordenadas[int(len(ordenadas) * 0.95) - 1], 3),
        "vazao_rps": round(total / parede, 1),
    }


async def principal(requisicoes: int, concorrencia: int) -> dict[str, Any]:
    from httpx import ASGITransport, AsyncClient

    from app.consumidores import service as consumidor_service
    from app.db.session import dispose_engine, reset_engine
    from app.main import criar_app
    from tests import suporte

    await suporte.limpar_tabelas(suporte.url_teste())
    reset_engine()
    app = criar_app()
    original = consumidor_service.registrar_uso

    async def sem_contador(*args: Any, **kwargs: Any) -> None:
        return None

    resultado: dict[str, Any] = {"requisicoes": requisicoes, "concorrencia": concorrencia}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://medicao") as http:
        criado = await http.post("/v1/tenants", json={"slug": "medicao-uso", "nome": "Medição"})
        cabecalho = {"X-API-Key": criado.json()["api_key"]}

        def chamar() -> Awaitable[Any]:
            return http.get("/v1/me", headers=cabecalho)

        for _ in range(20):  # aquecimento: pool, cache de plano, import tardio
            await chamar()
        for rotulo, carga in (("sequencial", 1), ("concorrente", concorrencia)):
            consumidor_service.registrar_uso = original
            com = await _medir(chamar, total=requisicoes, concorrencia=carga)
            consumidor_service.registrar_uso = sem_contador  # type: ignore[assignment]
            sem = await _medir(chamar, total=requisicoes, concorrencia=carga)
            consumidor_service.registrar_uso = original
            resultado[rotulo] = {
                "com_contador": com,
                "sem_contador": sem,
                "custo_por_requisicao_ms": round(com["media_ms"] - sem["media_ms"], 3),
            }
    await dispose_engine()
    return resultado


def main() -> None:
    argumentos = argparse.ArgumentParser(description=__doc__)
    argumentos.add_argument("--requisicoes", type=int, default=300)
    argumentos.add_argument("--concorrencia", type=int, default=20)
    lidos = argumentos.parse_args()
    from tests import suporte

    # O banco é o de teste (`TEST_DATABASE_NAME`, padrão `notasbr_test`), migrado e limpo como na suíte: a medição
    # nunca roda contra banco com dado de verdade. Definido antes de importar o app, que lê a configuração no import.
    os.environ["DATABASE_URL"] = suporte.url_teste()
    suporte.provisionar_banco()
    print(json.dumps(asyncio.run(principal(lidos.requisicoes, lidos.concorrencia)), indent=2))


if __name__ == "__main__":
    main()
