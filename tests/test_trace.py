"""Contexto de trace na borda (W3C Trace Context), `app/core/trace.py` + middleware.

O que se prova: o `traceparent` do chamador é continuado quando válido e **descartado** quando não é (entrada
não confiável: nada dele vai cru para o log); a resposta devolve o `traceparent` da API; todo log emitido durante a
requisição, de qualquer módulo, carrega `trace_id`/`span_id`/`request_id`; o contexto não vaza entre
requisições simultâneas nem depois da requisição ou da exceção.

Spans e exportação OTLP têm teste próprio (`tests/test_rastreamento.py`). Não se prova (ADR 0003): propagação até o worker.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re

import pytest
from app.core import trace
from app.core.logging import configurar_logging
from app.main import MiddlewareRequisicao
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
SPAN = "00f067aa0ba902b7"
VALIDO = f"00-{TRACE}-{SPAN}-01"
HEX32 = re.compile(r"^[0-9a-f]{32}$")
HEX16 = re.compile(r"^[0-9a-f]{16}$")


class TestIniciar:
    def test_continua_o_trace_do_chamador_com_span_novo(self) -> None:
        contexto = trace.iniciar(VALIDO, request_id="req-1")

        assert contexto.trace_id == TRACE
        assert contexto.pai == SPAN
        assert contexto.span_id != SPAN and HEX16.match(contexto.span_id)
        assert contexto.flags == "01"
        assert contexto.request_id == "req-1"
        assert contexto.traceparent() == f"00-{TRACE}-{contexto.span_id}-01"

    def test_cabecalho_em_maiusculas_e_com_espacos_e_normalizado_e_flag_preservada(self) -> None:
        contexto = trace.iniciar(f"  00-{TRACE.upper()}-{SPAN.upper()}-00  ")

        assert (contexto.trace_id, contexto.pai, contexto.flags) == (TRACE, SPAN, "00")

    @pytest.mark.parametrize(
        "entrada",
        [
            None,
            "",
            "lixo",
            f"01-{TRACE}-{SPAN}-01",  # versão desconhecida
            f"00-{'0' * 32}-{SPAN}-01",  # trace nulo
            f"00-{TRACE}-{'0' * 16}-01",  # span nulo
            f"00-{TRACE[:-1]}-{SPAN}-01",  # trace curto
            f"00-{TRACE}-{SPAN[:-1]}-01",  # span curto
            f"00-{TRACE}-{SPAN}-01-extra",  # sobra
            f"00-{TRACE[:-1]}g-{SPAN}-01",  # não hexadecimal
            f"00-{TRACE}-{SPAN}-01\n" + '{"nivel": "FALSO"}',  # tentativa de injetar linha no log
        ],
    )
    def test_entrada_invalida_e_descartada_e_comeca_trace_novo(self, entrada: str | None) -> None:
        contexto = trace.iniciar(entrada)

        assert contexto.pai is None
        assert HEX32.match(contexto.trace_id) and contexto.trace_id != TRACE
        assert HEX16.match(contexto.span_id)
        assert contexto.trace_id not in ("0" * 32,)

    def test_dois_inicios_sem_cabecalho_nao_repetem_id(self) -> None:
        assert trace.iniciar(None).trace_id != trace.iniciar(None).trace_id


class TestFiltro:
    @staticmethod
    def _registro(**extra: object) -> logging.LogRecord:
        registro = logging.LogRecord("t", logging.INFO, __file__, 1, "msg", (), None)
        registro.__dict__.update(extra)
        return registro

    def test_fora_de_requisicao_nao_acrescenta_nada(self) -> None:
        registro = self._registro()

        assert trace.FiltroTrace().filter(registro) is True
        assert not {"trace_id", "span_id", "request_id"} & set(registro.__dict__)

    def test_dentro_acrescenta_e_nao_sobrescreve_o_que_o_registro_ja_traz(self) -> None:
        token = trace.definir(trace.iniciar(VALIDO, request_id="req-ctx"))
        try:
            novo = self._registro()
            explicito = self._registro(request_id="req-explicito")
            trace.FiltroTrace().filter(novo)
            trace.FiltroTrace().filter(explicito)
        finally:
            trace.restaurar(token)

        assert (novo.trace_id, novo.request_id) == (TRACE, "req-ctx")  # type: ignore[attr-defined]
        assert explicito.request_id == "req-explicito"  # type: ignore[attr-defined]
        assert trace.atual() is None

    def test_contexto_sem_request_id_nao_inventa_um(self) -> None:
        token = trace.definir(trace.iniciar(VALIDO))
        try:
            registro = self._registro()
            trace.FiltroTrace().filter(registro)
        finally:
            trace.restaurar(token)

        assert "request_id" not in registro.__dict__
        assert registro.trace_id == TRACE  # type: ignore[attr-defined]


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(MiddlewareRequisicao)
    interno = logging.getLogger("app.modulo_qualquer")

    @app.get("/loga")
    async def loga() -> dict[str, str | None]:
        interno.info("dentro_do_handler")
        atual = trace.atual()
        return {"trace_id": atual.trace_id if atual else None}

    @app.get("/lenta/{nome}")
    async def lenta(nome: str) -> dict[str, str]:
        await asyncio.sleep(0.05)
        interno.info("depois_da_espera", extra={"nome": nome})
        return {"nome": nome}

    @app.get("/explode")
    async def explode() -> None:
        raise RuntimeError("falha proposital")

    return app


@pytest.fixture
def linhas_de_log():
    """Log como em produção: o handler, o filtro e o formatador que `configurar_logging` instala, em memória."""
    raiz = logging.getLogger()
    nivel, manipuladores = raiz.level, list(raiz.handlers)
    configurar_logging("INFO", json_output=True)
    destino = io.StringIO()
    raiz.handlers[0].setStream(destino)  # type: ignore[attr-defined]

    def ler() -> list[dict]:
        return [json.loads(linha) for linha in destino.getvalue().splitlines()]

    yield ler

    raiz.setLevel(nivel)
    for atual in list(raiz.handlers):
        raiz.removeHandler(atual)
    for original in manipuladores:
        raiz.addHandler(original)


class TestNaRequisicao:
    async def test_resposta_devolve_traceparent_da_api_no_mesmo_trace(self) -> None:
        async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as http:
            resposta = await http.get("/loga", headers={"traceparent": VALIDO})

        casado = re.match(rf"^00-{TRACE}-([0-9a-f]{{16}})-01$", resposta.headers["traceparent"])
        assert casado and casado.group(1) != SPAN
        assert resposta.json() == {"trace_id": TRACE}

    async def test_sem_cabecalho_ou_com_lixo_a_api_comeca_um_trace(self) -> None:
        async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as http:
            sem = await http.get("/loga")
            lixo = await http.get("/loga", headers={"traceparent": "isto-nao-e-trace"})

        for resposta in (sem, lixo):
            assert re.match(r"^00-[0-9a-f]{32}-[0-9a-f]{16}-01$", resposta.headers["traceparent"])
            assert "isto-nao-e-trace" not in resposta.headers["traceparent"]
        assert sem.json()["trace_id"] != lixo.json()["trace_id"]

    async def test_todo_log_da_requisicao_carrega_trace_span_e_request_id(
        self, linhas_de_log
    ) -> None:
        async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as http:
            resposta = await http.get(
                "/loga", headers={"traceparent": VALIDO, "X-Request-ID": "req-42"}
            )
        span = resposta.headers["traceparent"].split("-")[2]

        por_mensagem = {linha["mensagem"]: linha for linha in linhas_de_log()}
        for mensagem in ("dentro_do_handler", "requisicao"):
            linha = por_mensagem[mensagem]
            assert (linha["trace_id"], linha["span_id"], linha["request_id"]) == (
                TRACE,
                span,
                "req-42",
            )

    async def test_log_fora_da_requisicao_nao_tem_trace_e_o_contexto_e_limpo(
        self, linhas_de_log
    ) -> None:
        async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as http:
            await http.get("/loga", headers={"traceparent": VALIDO})
        logging.getLogger("app.boot").info("depois_da_requisicao")

        assert trace.atual() is None
        assert (
            "trace_id"
            not in {linha["mensagem"]: linha for linha in linhas_de_log()}["depois_da_requisicao"]
        )

    async def test_excecao_nao_trata_deixa_log_com_trace_e_limpa_o_contexto(
        self, linhas_de_log
    ) -> None:
        async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as http:
            with pytest.raises(RuntimeError):
                await http.get("/explode", headers={"traceparent": VALIDO})

        falha = next(linha for linha in linhas_de_log() if linha["mensagem"] == "requisicao_falhou")
        assert falha["trace_id"] == TRACE
        assert trace.atual() is None

    async def test_requisicoes_simultaneas_nao_misturam_contexto(self, linhas_de_log) -> None:
        traces = {f"{i:032x}": f"nome{i}" for i in range(1, 9)}

        async def chamar(http: AsyncClient, trace_id: str, nome: str) -> None:
            await http.get(f"/lenta/{nome}", headers={"traceparent": f"00-{trace_id}-{SPAN}-01"})

        async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as http:
            await asyncio.gather(*(chamar(http, t, n) for t, n in traces.items()))

        depois = [linha for linha in linhas_de_log() if linha["mensagem"] == "depois_da_espera"]
        assert len(depois) == len(traces)
        for linha in depois:
            assert traces[linha["trace_id"]] == linha["nome"]
