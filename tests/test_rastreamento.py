"""Rastreamento opcional por OTLP (`app/core/rastreamento.py`, ADR 0003).

O que se prova: com a configuração, uma emissão de NF-e vira **um** trace (requisição, banco e autorizador), continua o
trace do chamador e sai de verdade por OTLP/HTTP para um coletor local; nenhum atributo fora da lista fechada e nenhum
documento, chave de acesso, nome, valor ou texto de exceção em span nenhum; sem a configuração nada é criado.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from app.core import rastreamento, trace
from app.core.config import get_settings
from app.core.servicos_soap import ServicoSoap
from app.db import session as sessao_do_app
from app.nfe.transporte import ClienteSefaz, ErroTransporte
from app.nfse.executor import em_thread
from lxml import etree
from opentelemetry import trace as otel
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.nfe_comum import autorizar_enviado
from tests.test_nfe_emissao_servico import PEDIDO

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
PAI = "00f067aa0ba902b7"
COLETOR = "http://127.0.0.1:1/v1/traces"


def _conf(url: str = COLETOR, amostragem: float = 1.0):
    return get_settings().model_copy(
        update={"rastreamento_otlp_url": url, "rastreamento_amostragem": amostragem}
    )


@pytest.fixture
async def exportador(banco_limpo: str):
    """Ligado antes de o engine do app nascer (o ouvinte do banco entra na criação dele)."""
    memoria = InMemorySpanExporter()
    assert rastreamento.ligar(_conf(), exportador=memoria) is True
    try:
        yield memoria
    finally:
        rastreamento.desligar()


def _um(spans, nome: str):
    (achado,) = [s for s in spans if s.name == nome]
    return achado


def _textos(valor) -> list[str]:
    if isinstance(valor, dict):
        return [t for v in valor.values() for t in _textos(v)]
    if isinstance(valor, list | tuple):
        return [t for v in valor for t in _textos(v)]
    return [valor] if isinstance(valor, str) and valor else []


class TestEmissao:
    async def test_emissao_e_um_trace_so_sem_dado_de_ninguem(
        self, exportador, cliente, tenant_pronto, transporte_falso
    ) -> None:
        transporte_falso["impl"] = autorizar_enviado
        exportador.clear()
        resposta = await cliente.post(
            "/v1/nfe/emitir",
            json=PEDIDO,
            headers={
                **tenant_pronto["cabecalho"],
                "Idempotency-Key": "rastro-0001",
                "traceparent": f"00-{TRACE}-{PAI}-01",
            },
        )
        assert resposta.status_code == 201, resposta.text
        spans = exportador.get_finished_spans()

        raiz = _um(spans, "POST /v1/nfe/emitir")
        assert dict(raiz.attributes) == {
            "http.request.method": "POST",
            "http.route": "/v1/nfe/emitir",
            "http.response.status_code": 201,
        }
        assert f"{raiz.parent.span_id:016x}" == PAI
        assert resposta.headers["traceparent"] == f"00-{TRACE}-{raiz.context.span_id:016x}-01"
        assert {f"{s.context.trace_id:032x}" for s in spans} == {TRACE}

        (chamada,) = [s for s in spans if s.name.startswith("autorizador ")]
        assert chamada.parent.span_id == raiz.context.span_id
        assert chamada.attributes["autorizador.cstat"] == "100"
        assert chamada.attributes["server.address"].endswith("invalida")

        banco = [s for s in spans if s.name.startswith("postgresql ")]
        assert {"SELECT", "INSERT"} <= {s.attributes["db.operation.name"] for s in banco}
        assert {s.parent.span_id for s in banco} == {raiz.context.span_id}
        # A chamada ao autorizador não acontece dentro de um comando do banco nem o contrário.
        assert all(
            s.end_time <= chamada.start_time or s.start_time >= chamada.end_time for s in banco
        )

        for s in spans:
            assert set(s.attributes) <= rastreamento.ATRIBUTOS, s.name
            assert s.events == (), s.name
        saida = "\n".join(s.to_json() for s in spans)
        corpo = resposta.json()
        proibidos = {
            corpo["chave"],
            corpo["protocolo"],
            tenant_pronto["cabecalho"]["X-API-Key"],
            tenant_pronto["tenant"]["id"],
            *(t for t in _textos(PEDIDO) if len(t) >= 5),
        }
        assert PEDIDO["emitente"]["cnpj"] in proibidos
        assert [p for p in proibidos if p in saida] == []

    async def test_chave_no_caminho_vira_template(self, exportador, cliente, tenant_pronto) -> None:
        exportador.clear()
        chave = "52261211222333000181550010000000011000000017"
        await cliente.get(f"/v1/nfe/{chave}/danfe", headers=tenant_pronto["cabecalho"])
        spans = exportador.get_finished_spans()
        assert any("{chave}" in s.name for s in spans), [s.name for s in spans]
        assert chave not in "\n".join(s.to_json() for s in spans)

    async def test_telemetria_nativa_do_fastapi_nao_grava_o_caminho(
        self, exportador, cliente, monkeypatch
    ) -> None:
        """Ela usa o provedor global e grava `url.path` e `url.query`; fica desligada mesmo com um provedor lá."""
        monkeypatch.setattr(otel, "get_tracer_provider", lambda: rastreamento._provedor)
        resposta = await cliente.get("/health/live?cnpj=11222333000181")
        assert resposta.status_code == 200
        assert [s.name for s in exportador.get_finished_spans()] == ["GET /health/live"]


class TestRequisicao:
    async def test_rota_desconhecida_e_metodo_inventado_nao_levam_texto_do_cliente(
        self, exportador, cliente
    ) -> None:
        await cliente.request("11144477735", "/nada/11144477735")
        (span,) = exportador.get_finished_spans()
        assert span.attributes["http.request.method"] == "OUTRO"
        assert "11144477735" not in span.to_json()

    async def test_excecao_nao_tratada_marca_500_e_so_o_tipo(
        self, exportador, app_teste, cliente
    ) -> None:
        @app_teste.get("/quebra")
        async def quebra() -> None:
            raise KeyError("segredo 11144477735")

        with pytest.raises(KeyError):
            await cliente.get("/quebra")
        (span,) = exportador.get_finished_spans()
        assert span.name == "GET /quebra"
        assert span.attributes["http.response.status_code"] == 500
        assert span.attributes["error.type"] == "KeyError"
        assert span.status.status_code is otel.StatusCode.ERROR
        assert "segredo" not in span.to_json() and span.events == ()

    async def test_500_devolvido_sem_excecao_e_erro_e_404_nao(
        self, exportador, app_teste, cliente
    ) -> None:
        from fastapi.responses import JSONResponse

        @app_teste.get("/quinhentos")
        async def quinhentos() -> JSONResponse:
            return JSONResponse({}, status_code=500)

        await cliente.get("/quinhentos")
        await cliente.get("/nao-existe")
        erro, ausente = exportador.get_finished_spans()
        assert erro.attributes["error.type"] == "500"
        assert ausente.status.status_code is otel.StatusCode.UNSET

    async def test_amostragem_zero_nao_exporta_nem_com_o_chamador_pedindo(
        self, banco_limpo, cliente
    ) -> None:
        memoria = InMemorySpanExporter()
        rastreamento.ligar(_conf(amostragem=0.0), exportador=memoria)
        try:
            resposta = await cliente.get(
                "/health/live", headers={"traceparent": f"00-{TRACE}-{PAI}-01"}
            )
        finally:
            rastreamento.desligar()
        assert memoria.get_finished_spans() == ()
        assert resposta.headers["traceparent"].startswith(f"00-{TRACE}-")
        assert resposta.headers["traceparent"].endswith("-00")

    async def test_log_da_requisicao_leva_os_ids_do_span(
        self, exportador, app_teste, cliente
    ) -> None:
        vistos: list[trace.ContextoTrace | None] = []

        @app_teste.get("/contexto")
        async def contexto() -> None:
            vistos.append(trace.atual())

        await cliente.get("/contexto")
        (span,) = exportador.get_finished_spans()
        (visto,) = vistos
        assert visto is not None
        assert (visto.trace_id, visto.span_id) == (
            f"{span.context.trace_id:032x}",
            f"{span.context.span_id:016x}",
        )


class TestBanco:
    async def test_erro_do_banco_entra_pelo_tipo_sem_sql_nem_parametro(self, exportador) -> None:
        async with sessao_do_app.obter_engine().connect() as conexao:
            with rastreamento.autorizador("teste"), pytest.raises(DBAPIError):
                await conexao.execute(
                    text("SELECT CAST(:v AS integer) / 0, 'literal-secreto'"), {"v": 7}
                )
        banco = _um(exportador.get_finished_spans(), "postgresql SELECT")
        assert banco.attributes["error.type"]
        assert banco.status.status_code is otel.StatusCode.ERROR
        assert "literal-secreto" not in banco.to_json() and "CAST" not in banco.to_json()

    async def test_comando_fora_de_requisicao_ou_job_nao_vira_trace(self, exportador) -> None:
        async with sessao_do_app.obter_engine().connect() as conexao:
            assert (await conexao.execute(text("SELECT 1"))).scalar_one() == 1
            with pytest.raises(DBAPIError):
                await conexao.execute(text("SELECT 1/0"))
        assert exportador.get_finished_spans() == ()

    async def test_engine_criado_ligado_e_usado_depois_de_desligar(self, exportador) -> None:
        async with sessao_do_app.obter_engine().connect() as conexao:
            rastreamento.desligar()
            assert (await conexao.execute(text("SELECT 1"))).scalar_one() == 1
        assert exportador.get_finished_spans() == ()

    @pytest.mark.parametrize(
        ("comando", "operacao"),
        [
            ("select 1", "SELECT"),
            ("\n  INSERT INTO x", "INSERT"),
            ("11144477735 x", "OUTRO"),
            ("  ", "OUTRO"),
        ],
    )
    def test_nome_da_operacao_vem_de_lista_fechada(self, comando: str, operacao: str) -> None:
        assert rastreamento.operacao_sql(comando) == operacao


class TestAutorizador:
    async def test_queda_da_rede_marca_o_tipo_e_nao_o_texto(self, exportador) -> None:
        from app.core import servicos_soap

        class Caido:
            async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
                raise TimeoutError("sem resposta para 11144477735")

        servico = next(v for v in vars(servicos_soap).values() if isinstance(v, ServicoSoap))
        with pytest.raises(ErroTransporte):
            await ClienteSefaz(Caido()).chamar(
                url="https://sefaz.invalida/ws/11144477735", xml_fiscal=b"<a/>", servico=servico
            )
        (span,) = exportador.get_finished_spans()
        assert dict(span.attributes) == {
            "autorizador.servico": servico.nome,
            "server.address": "sefaz.invalida",
            "error.type": "ErroTransporte",
        }
        assert "11144477735" not in span.to_json()

    @pytest.mark.parametrize(
        ("xml", "esperado"),
        [
            ("<r><cStat>104</cStat><p><cStat>100</cStat></p></r>", "100"),
            ("<r><cStat>107</cStat></r>", "107"),
            ("<r/>", None),
            ("<r><cStat/></r>", None),
            ("<r><cStat>11144477735</cStat></r>", None),
        ],
    )
    async def test_cstat_do_documento_e_so_codigo(self, exportador, xml, esperado) -> None:
        with rastreamento.autorizador("x") as span:
            rastreamento.anotar_cstat(span, etree.fromstring(xml))
        (gravado,) = exportador.get_finished_spans()
        assert gravado.attributes.get("autorizador.cstat") == esperado

    async def test_sefin_em_thread_leva_so_o_nome_da_chamada(self, exportador) -> None:
        def consultar_nfse(chave: str) -> str:
            return chave

        assert await em_thread(consultar_nfse, "5" * 50) == "5" * 50
        (span,) = exportador.get_finished_spans()
        assert dict(span.attributes) == {"autorizador.servico": "sefin.consultar_nfse"}


class TestJob:
    async def test_job_abre_o_proprio_trace_e_o_banco_entra_nele(self, exportador) -> None:
        @rastreamento.job
        async def tarefa(ctx: dict) -> str:
            async with sessao_do_app.obter_engine().connect() as conexao:
                await conexao.execute(text("SELECT 1"))
            return ctx["lote"]

        assert tarefa.__name__ == "tarefa" and tarefa.__qualname__.endswith("tarefa")
        assert await tarefa({"lote": "11144477735"}) == "11144477735"
        banco, job = exportador.get_finished_spans()
        assert job.name == "job tarefa" and dict(job.attributes) == {"job.nome": "tarefa"}
        assert banco.parent.span_id == job.context.span_id

    async def test_worker_liga_ao_iniciar_e_desliga_ao_encerrar(self, monkeypatch) -> None:
        from app.worker import main as worker

        chamadas: list[str] = []
        monkeypatch.setattr(worker.rastreamento, "ligar", lambda conf: chamadas.append("ligar"))
        monkeypatch.setattr(worker.rastreamento, "desligar", lambda: chamadas.append("desligar"))
        await worker.ao_iniciar({})
        await worker.ao_encerrar({})
        assert chamadas == ["ligar", "desligar"]


class TestConfiguracao:
    async def test_desligado_por_padrao_nada_e_criado(self, banco_limpo, cliente) -> None:
        assert get_settings().rastreamento_otlp_url == ""
        assert rastreamento.ligar(get_settings()) is False
        assert rastreamento._provedor is None
        with rastreamento.autorizador("x") as span:
            assert span is None
            rastreamento.anotar_cstat(span, etree.fromstring("<r><cStat>100</cStat></r>"))
        resposta = await cliente.get("/health/live")
        assert resposta.headers["traceparent"].endswith("-01")
        engine = sessao_do_app.obter_engine()
        assert not engine.sync_engine.dispatch.before_cursor_execute

    def test_configurado_sem_o_extra_nao_sobe(self, monkeypatch) -> None:
        monkeypatch.setitem(__import__("sys").modules, "opentelemetry.sdk.trace", None)
        with pytest.raises(rastreamento.ErroRastreamento, match="otel"):
            rastreamento.ligar(_conf())
        assert rastreamento._provedor is None

    def test_provedor_global_fica_como_estava(self, exportador) -> None:
        assert otel.get_tracer_provider() is not rastreamento._provedor


def test_exporta_por_otlp_para_um_coletor_de_verdade() -> None:
    """O exportador OTLP/HTTP oficial contra um servidor local: o pedido chega, é protobuf e traz o span."""
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

    recebidos: list[tuple[str, bytes]] = []

    class Coletor(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            recebidos.append(
                (self.path, self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            )
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_: object) -> None:
            return

    servidor = HTTPServer(("127.0.0.1", 0), Coletor)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    try:
        assert rastreamento.ligar(
            _conf(url=f"http://127.0.0.1:{servidor.server_address[1]}/v1/traces")
        )
        with rastreamento.autorizador("nfe.autorizacao", url="https://sefaz.invalida/x"):
            pass
        rastreamento.desligar()  # descarrega o lote antes de encerrar
    finally:
        rastreamento.desligar()
        servidor.shutdown()
        servidor.server_close()
    ((caminho, corpo),) = recebidos
    assert caminho == "/v1/traces"
    pedido = ExportTraceServiceRequest.FromString(corpo)
    (recurso,) = pedido.resource_spans
    assert {a.key: a.value.string_value for a in recurso.resource.attributes}[
        "service.name"
    ] == "open_notas_br"
    assert [s.name for s in recurso.scope_spans[0].spans] == ["autorizador nfe.autorizacao"]
