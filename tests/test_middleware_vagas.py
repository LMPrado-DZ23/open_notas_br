"""Vagas do envio de arquivo da importação: a recusa vem antes do corpo, e a vaga sempre volta. Sem servidor."""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

import pytest
from app.core import middleware_vagas
from app.core.middleware_vagas import NO_PROCESSO, POR_CREDENCIAL, VagasDoEnvio

ENVIO = "/v2/nfse-nacional/importacoes"


class _Rota:
    """Lê o corpo e só responde quando o teste solta."""

    def __init__(self) -> None:
        self.solta = asyncio.Event()
        self.dentro = 0
        self.erro: Exception | None = None

    async def __call__(self, scope, receive, send) -> None:
        while (await receive()).get("more_body", False):
            pass
        self.dentro += 1
        if scope["type"] == "http":
            await self.solta.wait()
        if self.erro is not None:
            raise self.erro
        await receive()  # a espera pela desconexão, depois do corpo, não tem prazo
        await send({"type": "http.response.start", "status": 201, "headers": []})
        await send({"type": "http.response.body", "body": b""})


class _Pedido:
    def __init__(
        self,
        vagas: VagasDoEnvio,
        chave: str | None,
        *,
        path: str = ENVIO,
        method: str = "POST",
        parado: bool = False,
    ) -> None:
        self.lidos = 0
        self.enviados: list[dict[str, Any]] = []
        self.parado = parado
        cabecalhos = [] if chave is None else [(b"x-api-key", chave.encode())]
        scope = {"type": "http", "method": method, "path": path, "headers": cabecalhos}
        self.tarefa = asyncio.create_task(vagas(scope, self._receive, self._send))

    async def _receive(self) -> dict[str, Any]:
        self.lidos += 1
        if self.parado:
            await asyncio.Event().wait()
        return {"type": "http.request", "body": b"x", "more_body": False}

    async def _send(self, mensagem: dict[str, Any]) -> None:
        self.enviados.append(mensagem)

    async def fim(self) -> None:
        async with asyncio.timeout(10):
            await self.tarefa

    @property
    def status(self) -> int:
        return int(self.enviados[0]["status"])


async def _ate(rota: _Rota, quantos: int) -> None:
    async with asyncio.timeout(10):
        while rota.dentro < quantos:
            await asyncio.sleep(0)


async def test_processo_cheio_recusa_sem_ler_o_corpo_e_a_vaga_volta() -> None:
    rota = _Rota()
    vagas = VagasDoEnvio(rota)
    cheios = [_Pedido(vagas, f"chave-{n}") for n in range(NO_PROCESSO)]
    await _ate(rota, NO_PROCESSO)
    recusado = _Pedido(vagas, "outra")
    await recusado.fim()
    assert (recusado.status, recusado.lidos) == (429, 0)
    assert dict(recusado.enviados[0]["headers"])[b"retry-after"] == b"5"
    corpo = json.loads(recusado.enviados[1]["body"])
    assert corpo["codigo"] == "IMPORTACAO_FILA_CHEIA" and corpo["instance"] == ENVIO
    # As outras rotas e os outros métodos não disputam a vaga.
    livres = [
        _Pedido(vagas, "outra", path=f"{ENVIO}/id/confirmar"),
        _Pedido(vagas, "outra", method="GET"),
    ]
    await _ate(rota, NO_PROCESSO + 2)
    rota.solta.set()
    await asyncio.gather(*(p.fim() for p in [*cheios, *livres]))
    assert {p.status for p in [*cheios, *livres]} == {201}
    depois = _Pedido(vagas, "outra")
    await depois.fim()
    assert depois.status == 201 and not vagas._ocupadas


async def test_uma_credencial_nao_ocupa_todas_as_vagas() -> None:
    rota = _Rota()
    vagas = VagasDoEnvio(rota)
    dela = [_Pedido(vagas, "a") for _ in range(POR_CREDENCIAL)]
    await _ate(rota, POR_CREDENCIAL)
    a_mais, outra = _Pedido(vagas, "a"), _Pedido(vagas, "b")
    await a_mais.fim()
    assert (a_mais.status, a_mais.lidos) == (429, 0)
    rota.solta.set()
    await asyncio.gather(outra.fim(), *(p.fim() for p in dela))
    assert outra.status == 201


async def test_envio_parado_devolve_a_vaga(monkeypatch) -> None:
    """Quem abre o envio e não manda o arquivo não segura a vaga dos outros."""
    monkeypatch.setattr(middleware_vagas, "PRAZO_DO_ENVIO_S", 0.05)
    vagas = VagasDoEnvio(_Rota())
    parado = _Pedido(vagas, None, parado=True)
    await parado.fim()
    assert parado.status == 429 and not vagas._ocupadas
    assert "0.05 s" in json.loads(parado.enviados[1]["body"])["detail"]


@pytest.mark.parametrize("falha", [RuntimeError("x"), TimeoutError("da rota")])
async def test_erro_da_rota_passa_e_devolve_a_vaga(falha: Exception) -> None:
    """O prazo é o do envio: `TimeoutError` da rota, com o corpo já lido, não é fila cheia."""
    rota = _Rota()
    rota.erro = falha
    rota.solta.set()
    vagas = VagasDoEnvio(rota)
    pedido = _Pedido(vagas, "a")
    with pytest.raises(type(falha)):
        await pedido.fim()
    assert not pedido.enviados and not vagas._ocupadas


async def test_cliente_que_desiste_devolve_a_vaga() -> None:
    rota = _Rota()
    vagas = VagasDoEnvio(rota)
    pedido = _Pedido(vagas, "a")
    await _ate(rota, 1)
    pedido.tarefa.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pedido.tarefa
    assert not vagas._ocupadas


async def test_o_que_nao_e_http_passa_direto() -> None:
    rota = _Rota()

    async def nada(*_a: object) -> dict[str, Any]:
        return {}

    await VagasDoEnvio(rota)({"type": "lifespan"}, nada, nada)
    assert rota.dentro == 1
