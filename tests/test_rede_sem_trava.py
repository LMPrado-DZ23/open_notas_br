"""O vigia de `tests/rede_sem_trava.py` enxerga o que deve e só o que deve.

Sem estes casos o vigia podia estar mudo (nunca acusando) e a suíte inteira passar. Cada caso usa um `Vigia` próprio,
isolado do automático da fixture, que falharia o teste no fim.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator

import httpx
import pytest
from app.core import auditoria
from app.core.idempotencia import travar
from app.db.session import obter_sessionmaker
from sqlalchemy import event
from sqlalchemy.pool import Pool

from tests.rede_sem_trava import ConexoesDaTarefa, Vigia, caminho_em_app


@pytest.fixture
def vigia() -> Iterator[Vigia]:
    isolado = Vigia()
    event.listen(Pool, "checkout", isolado.conexoes.ao_pegar)
    event.listen(Pool, "checkin", isolado.conexoes.ao_devolver)
    yield isolado
    event.remove(Pool, "checkout", isolado.conexoes.ao_pegar)
    event.remove(Pool, "checkin", isolado.conexoes.ao_devolver)


async def _audita(sessao, tenant_id: uuid.UUID) -> None:
    await auditoria.registrar(
        sessao, acao="teste.vigia", recurso_tipo="teste", ator="teste", tenant_id=tenant_id
    )


async def test_cadeia_travada_por_quem_chama_e_grave(vigia: Vigia, sessao_db, tenant_id) -> None:
    await _audita(sessao_db, tenant_id)  # sem commit: a cabeça da cadeia fica travada

    await vigia.conferir("SOAP teste")

    assert len(vigia.graves) == 1 and vigia.avisos == {}
    texto = next(iter(vigia.graves.values()))
    assert "SOAP teste" in texto and "cabeça da cadeia de auditoria" in texto
    assert "caminho:" in texto and "teste:" in texto
    assert vigia.conferencias == 1


async def test_depois_do_commit_nao_acusa(vigia: Vigia, sessao_db, tenant_id) -> None:
    await _audita(sessao_db, tenant_id)
    await sessao_db.commit()

    await vigia.conferir("SOAP teste")

    assert vigia.graves == {} and vigia.avisos == {}


async def test_cadeia_travada_por_outra_tarefa_nao_e_de_quem_chama(vigia: Vigia, tenant_id) -> None:
    """Outra requisição entre o INSERT da trilha e o COMMIT não está esperando a rede: não é acusada."""
    travada, solta = asyncio.Event(), asyncio.Event()

    async def outra_requisicao() -> None:
        async with obter_sessionmaker()() as sessao:
            await _audita(sessao, tenant_id)
            travada.set()
            await solta.wait()
            await sessao.rollback()

    tarefa = asyncio.create_task(outra_requisicao())
    try:
        await travada.wait()
        await vigia.conferir("SOAP teste")
    finally:
        solta.set()
        await tarefa

    assert vigia.graves == {} and vigia.avisos == {}
    assert vigia.conferencias == 0, "sem conexão do chamador em mãos, nem abre a segunda conexão"


async def test_trava_advisory_e_de_linha_sao_aviso(vigia: Vigia, sessao_db, tenant_id) -> None:
    await travar(sessao_db, tenant_id, "vigia-teste")

    await vigia.conferir("HTTP POST destino")

    assert vigia.graves == {}
    assert len(vigia.avisos) == 1
    assert "advisory" in next(iter(vigia.avisos.values()))


async def test_conexao_devolvida_ao_pool_deixa_de_contar(
    vigia: Vigia, sessao_db, tenant_id
) -> None:
    await _audita(sessao_db, tenant_id)
    await sessao_db.rollback()  # devolve a conexão ao pool

    await vigia.conferir("SOAP teste")

    assert vigia.graves == {} and vigia.conferencias == 0


async def test_cliente_do_teste_por_asgi_nao_e_rede() -> None:
    from tests.rede_sem_trava import _pedido_http

    cliente = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=lambda *a: None), base_url="http://test"
    )
    real = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(204)))
    pedido = httpx.Request("POST", "https://destino.exemplo/hook")
    try:
        assert _pedido_http(cliente, httpx.Request("GET", "http://test/x")) is None
        assert _pedido_http(real, pedido) == "HTTP POST destino.exemplo"
    finally:
        await cliente.aclose()
        await real.aclose()


def test_caminho_so_tem_quadros_de_app() -> None:
    assert caminho_em_app() == "(fora de app/: chamada direta do teste)"


def test_conexoes_da_tarefa_sem_tarefa_corrente_nao_guarda_nada() -> None:
    conexoes = ConexoesDaTarefa()
    conexoes.ao_pegar(object(), object(), None)
    assert conexoes.pids_da_tarefa_atual() == []
