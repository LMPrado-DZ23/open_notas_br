"""Trava de idempotência sem relógio, para testes de concorrência determinísticos.

`app.core.idempotencia.travar` tenta `pg_try_advisory_xact_lock` em laço e, passado `ESPERA_MAXIMA_S`, responde
409 `IDEMPOTENCIA_EM_ANDAMENTO` (retentável). Teste de concorrência que afirma um desfecho só — "a segunda espera
e encontra o registro", "a segunda recebe 422" — supõe que a primeira libera a trava antes do prazo. Sob carga a
suposição cai e o teste vira moeda: 409 em vez de 422, sem defeito nenhum no código.

Aqui o tempo sai da equação:

- `controlar_trava(monkeypatch, espera_maxima_s=...)` fixa o prazo: `0` produz o 409 na primeira tentativa
  ocupada; `SEM_PRAZO_S` faz a segunda requisição esperar até a primeira terminar;
- o `asyncio.sleep` entre tentativas vira `sleep(0)` (só cede o laço) e avisa, pelo evento `ocupada`, que alguém
  encontrou a trava ocupada. O teste espera esse evento em vez de dormir um tempo "suficiente".

A ordem entre as requisições é imposta por eventos (`asyncio.Event`) nos dublês, não por `sleep`.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import pytest

#: Prazo que nunca vence no teste: a requisição que espera só sai quando a outra libera a trava.
SEM_PRAZO_S = 1e9


@dataclass
class TravaControlada:
    """Estado observável da trava durante o teste."""

    #: Alguém tentou a trava, encontrou-a ocupada e vai tentar de novo.
    ocupada: asyncio.Event = field(default_factory=asyncio.Event)
    tentativas_ocupadas: int = 0

    async def ate_ficar_ocupada(self, *tarefas: asyncio.Task) -> None:
        """Espera até alguém encontrar a trava ocupada.

        Se as tarefas terminarem antes (erro, ou não chegaram à trava), falha com mensagem clara em vez de
        pendurar o teste.
        """
        await ate(self.ocupada, *tarefas)


async def ate(evento: asyncio.Event, *tarefas: asyncio.Task) -> None:
    """Espera o evento; se as tarefas terminarem antes, falha em vez de pendurar o teste."""
    espera = asyncio.ensure_future(evento.wait())
    try:
        await asyncio.wait({espera, *tarefas}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        espera.cancel()
    if not evento.is_set():
        for tarefa in tarefas:
            if tarefa.done() and tarefa.exception() is not None:
                raise tarefa.exception()  # type: ignore[misc]
        raise AssertionError("a tarefa terminou antes de chegar ao ponto esperado")


def controlar_trava(
    monkeypatch: pytest.MonkeyPatch, *, espera_maxima_s: float = SEM_PRAZO_S
) -> TravaControlada:
    """Troca o prazo e a espera de `travar` por versões sem relógio de parede nem sleep real."""
    from app.core import idempotencia

    estado = TravaControlada()
    dormir = asyncio.sleep

    class _AsyncioSemRelogio:
        """Só o que `travar` usa de `asyncio`."""

        get_running_loop = staticmethod(asyncio.get_running_loop)

        @staticmethod
        async def sleep(_segundos: float) -> None:
            estado.tentativas_ocupadas += 1
            estado.ocupada.set()
            await dormir(0)

    monkeypatch.setattr(idempotencia, "asyncio", _AsyncioSemRelogio)
    monkeypatch.setattr(idempotencia, "ESPERA_MAXIMA_S", espera_maxima_s)
    return estado


def em_andamento(resposta) -> bool:
    """`True` se a resposta é o 409 da trava ocupada até o prazo — contrato retentável, não erro do código."""
    if resposta.status_code != 409:
        return False
    corpo = resposta.json()
    assert corpo["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO", resposta.text
    assert corpo["retryable"] is True, resposta.text
    return True


__all__ = ["SEM_PRAZO_S", "TravaControlada", "ate", "controlar_trava", "em_andamento"]
