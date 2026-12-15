"""Erro de banco não leva o valor do parâmetro ao log, à resposta nem à coluna de erro.

O SQLAlchemy escreve `[parameters: (...)]` no texto do erro quando o engine não usa `hide_parameters=True`. Esse texto
vai ao log (`exc_info`) e a qualquer lugar que guarde `str(exc)`: XML, CPF, nome e segredo selado passam por parâmetro.
"""

from __future__ import annotations

import logging
from typing import Annotated

import httpx
import pytest
from app.core.erro_seguro import descrever_erro
from app.db.models.enums import StatusWebhook
from app.db.models.ops import WebhookDelivery
from app.db.session import criar_engine, get_session, obter_sessionmaker
from app.webhooks import service as webhook_service
from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.exc import DataError, DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

MARCADOR = "MARCADOR-SEGREDO-7f3a9c"


def test_todo_engine_do_app_esconde_os_parametros() -> None:
    assert criar_engine().sync_engine.hide_parameters is True


async def test_erro_de_banco_na_rota_nao_vaza_o_parametro(
    app_teste, banco_limpo: str, caplog: pytest.LogCaptureFixture
) -> None:
    @app_teste.get("/_falha-de-banco")
    async def _falha(sessao: Annotated[AsyncSession, Depends(get_session)]) -> dict[str, str]:
        await sessao.execute(text("create temp table _falha (x varchar(3))"))
        # `varchar(3)` recusa o marcador: o servidor diz só "value too long", sem o valor.
        await sessao.execute(text("insert into _falha (x) values (:valor)"), {"valor": MARCADOR})
        return {"ok": "não chega aqui"}

    transporte = httpx.ASGITransport(app=app_teste, raise_app_exceptions=False)
    with caplog.at_level(logging.DEBUG):
        async with httpx.AsyncClient(transport=transporte, base_url="http://test") as http:
            resposta = await http.get("/_falha-de-banco")

    assert resposta.status_code == 500
    assert MARCADOR not in resposta.text
    assert "requisicao_falhou" in caplog.text, "o erro foi logado"
    assert "DataError" in caplog.text or "value too long" in caplog.text
    assert MARCADOR not in caplog.text, "o log não pode trazer o parâmetro"


def _erro_com_parametro(*, esconder: bool) -> DBAPIError:
    return DataError(
        "INSERT INTO t (x) VALUES ($1)",
        (MARCADOR,),
        Exception("value too long for type character varying(3)"),
        hide_parameters=esconder,
    )


def test_o_marcador_aparece_quando_os_parametros_nao_sao_escondidos() -> None:
    """Prova de que o teste enxerga o defeito: sem `hide_parameters`, `str(exc)` traz o valor."""
    assert MARCADOR in str(_erro_com_parametro(esconder=False))
    assert MARCADOR not in str(_erro_com_parametro(esconder=True))


def test_descrever_erro_so_diz_o_tipo_de_excecao_de_biblioteca() -> None:
    assert descrever_erro(_erro_com_parametro(esconder=False)) == "DataError"
    assert descrever_erro(RuntimeError("segredo")) == "RuntimeError"
    assert descrever_erro(KeyboardInterrupt()) == "KeyboardInterrupt"


def test_descrever_erro_mantem_a_mensagem_da_excecao_do_proprio_app() -> None:
    from app.batches.service import ErroDeLote

    assert descrever_erro(ErroDeLote("lote não encontrado")) == "ErroDeLote: lote não encontrado"
    assert descrever_erro(ErroDeLote("x" * 500), limite=10) == "ErroDeLote: " + "x" * 10
    assert descrever_erro(ErroDeLote("")) == "ErroDeLote"


async def test_erro_de_banco_na_entrega_do_webhook_nao_vai_para_a_coluna(
    cliente, sessao_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_webhook_dois_workers import _enfileirar

    await _enfileirar(cliente, sessao_db)

    async def receptor(_: httpx.Request) -> httpx.Response:
        raise _erro_com_parametro(esconder=False)

    async with (
        obter_sessionmaker()() as sessao,
        httpx.AsyncClient(transport=httpx.MockTransport(receptor)) as http,
    ):
        await webhook_service.processar_pendentes(sessao, limite=1, cliente=http)

    sessao_db.expire_all()
    falhou = (
        await sessao_db.execute(
            text("select ultimo_erro from webhook_deliveries where status = :s"),
            {"s": StatusWebhook.FALHOU.value},
        )
    ).scalar_one()
    assert falhou == "erro inesperado: DataError"
    assert MARCADOR not in falhou
    assert WebhookDelivery.__tablename__ == "webhook_deliveries"


async def test_log_da_entrega_inesperada_tem_o_tipo_e_a_pilha_sem_a_mensagem(
    cliente, sessao_db, caplog: pytest.LogCaptureFixture
) -> None:
    from tests.test_webhook_dois_workers import _enfileirar

    await _enfileirar(cliente, sessao_db)

    async def receptor(_: httpx.Request) -> httpx.Response:
        raise RuntimeError(f"cpf do cliente {MARCADOR}") from ValueError(MARCADOR)

    with caplog.at_level(logging.DEBUG):
        async with (
            obter_sessionmaker()() as sessao,
            httpx.AsyncClient(transport=httpx.MockTransport(receptor)) as http,
        ):
            await webhook_service.processar_pendentes(sessao, limite=1, cliente=http)

    registro = next(r for r in caplog.records if r.message == "webhook_entrega_inesperada")
    assert registro.erro == "RuntimeError"
    assert registro.exc_info is None
    assert "receptor" in registro.pilha and "raise RuntimeError" in registro.pilha, "a pilha segue"
    assert MARCADOR not in caplog.text
    assert MARCADOR not in registro.getMessage() + registro.pilha
