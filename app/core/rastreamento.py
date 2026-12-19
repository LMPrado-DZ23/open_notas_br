"""Spans OpenTelemetry da requisição, do job, do banco e da chamada ao autorizador (ADR 0003). Desligado por padrão.

Liga só com `RASTREAMENTO_OTLP_URL` (URL completa do coletor, com `/v1/traces`) e o extra `otel` instalado. Sem a
configuração nada é criado: os gerenciadores de contexto abaixo não fazem nada e o engine fica sem ouvinte.

**O que vai num atributo é lista fechada** (`ATRIBUTOS`): método, template da rota, status, operação SQL, serviço e
host do autorizador, `cStat` e o tipo da exceção. Nunca documento, chave de acesso, nome, valor, caminho cru, SQL,
parâmetro nem texto de exceção. Por isso:

- a telemetria nativa do FastAPI fica desligada em `app.main` (ela grava `url.path` e `url.query`, e a chave de acesso e
  o CNPJ vão no caminho) e os pacotes de instrumentação automática não entram;
- o provedor é deste módulo, nunca o global: biblioteca que fale OpenTelemetry não exporta nada por ele;
- exceção entra só pelo nome do tipo (`error.type`), como em `app.core.erro_seguro`.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Coroutine, Iterator, Mapping
from contextlib import contextmanager
from functools import wraps
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from lxml import etree
from opentelemetry import context as contexto_otel
from opentelemetry import trace as otel
from opentelemetry.trace import Span, SpanContext, SpanKind, StatusCode, TraceFlags
from sqlalchemy import event

from app.versao import APP_VERSION

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SpanExporter
    from sqlalchemy.ext.asyncio import AsyncEngine

    from app.core.config import Settings

logger = logging.getLogger(__name__)

ATRIBUTOS = frozenset(
    {
        "http.request.method",
        "http.route",
        "http.response.status_code",
        "db.system.name",
        "db.operation.name",
        "server.address",
        "autorizador.servico",
        "autorizador.cstat",
        "job.nome",
        "error.type",
    }
)
#: Primeira palavra do comando SQL que pode virar nome; qualquer outra entra como `OUTRO`.
OPERACOES_SQL = frozenset(
    {"SELECT", "INSERT", "UPDATE", "DELETE", "WITH", "SET", "SAVEPOINT", "RELEASE", "ROLLBACK"}
)

METODOS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
HTTP_500 = 500

_provedor: TracerProvider | None = None


class ErroRastreamento(RuntimeError):
    """O rastreamento foi pedido na configuração e não pode ser ligado."""


def ligar(settings: Settings, *, exportador: SpanExporter | None = None) -> bool:
    """Monta o provedor e o exportador OTLP/HTTP. Sem URL configurada não faz nada. Devolve se ficou ligado.

    `exportador` troca o OTLP (teste com exportador em memória). Falta do extra derruba a subida: quem configurou o
    coletor espera os spans, e seguir calado seria a instrumentação que só existe no nome.
    """
    global _provedor
    if not settings.rastreamento_otlp_url.strip():
        return False
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
        from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
    except ImportError as exc:
        raise ErroRastreamento(
            "RASTREAMENTO_OTLP_URL está definida e o extra `otel` não está instalado: "
            "pip install 'open_notas_br[app,otel]'"
        ) from exc
    desligar()
    amostra = TraceIdRatioBased(settings.rastreamento_amostragem)
    # O `sampled` do chamador é dado não confiável: ele não força a amostragem, só a proporção configurada decide.
    provedor = TracerProvider(
        sampler=ParentBased(root=amostra, remote_parent_sampled=amostra),
        resource=Resource({"service.name": "open_notas_br", "service.version": APP_VERSION}),
    )
    provedor.add_span_processor(
        SimpleSpanProcessor(exportador)
        if exportador is not None
        else BatchSpanProcessor(
            OTLPSpanExporter(endpoint=settings.rastreamento_otlp_url.strip(), timeout=5)
        )
    )
    _provedor = provedor
    logger.info("rastreamento_ligado", extra={"amostragem": settings.rastreamento_amostragem})
    return True


def desligar() -> None:
    """Envia o que falta e descarta o provedor. Bloqueia até o prazo do exportador: fora do laço de eventos."""
    global _provedor
    provedor, _provedor = _provedor, None
    if provedor is not None:
        provedor.shutdown()


@contextmanager
def _span(
    nome: str,
    tipo: SpanKind,
    atributos: Mapping[str, str | int],
    *,
    pai: contexto_otel.Context | None = None,
) -> Iterator[Span | None]:
    if _provedor is None:
        yield None
        return
    with _provedor.get_tracer("open_notas_br").start_as_current_span(
        nome,
        context=pai,
        kind=tipo,
        attributes=atributos,
        # O padrão grava a mensagem e a pilha da exceção no span.
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except BaseException as exc:
            marcar_erro(span, type(exc).__name__)
            raise


def marcar_erro(span: Span, tipo: str) -> None:
    span.set_attribute("error.type", tipo)
    span.set_status(StatusCode.ERROR)


def _metodo(metodo: str) -> str:
    """O método é texto de quem chama: fora da lista, vira nome fixo."""
    return metodo if metodo in METODOS else "OUTRO"


@contextmanager
def requisicao(metodo: str, *, trace_id: str, pai: str | None) -> Iterator[Span | None]:
    """Span da requisição. `trace_id` e `pai` vêm do `traceparent` já validado em `app.core.trace`."""
    contexto = contexto_otel.Context()
    if pai is not None:
        remoto = SpanContext(
            int(trace_id, 16),
            int(pai, 16),
            is_remote=True,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        )
        contexto = otel.set_span_in_context(otel.NonRecordingSpan(remoto), contexto)
    nome = _metodo(metodo)
    with _span(nome, SpanKind.SERVER, {"http.request.method": nome}, pai=contexto) as span:
        yield span


def concluir_requisicao(span: Span | None, *, metodo: str, rota: str, status: int) -> None:
    """Template da rota e status, conhecidos só depois do roteador."""
    if span is None:
        return
    span.update_name(f"{_metodo(metodo)} {rota}")
    span.set_attribute("http.route", rota)
    span.set_attribute("http.response.status_code", status)
    if status >= HTTP_500:
        marcar_erro(span, str(status))


@contextmanager
def autorizador(servico: str, *, url: str | None = None) -> Iterator[Span | None]:
    """Span da chamada ao autorizador. Da URL sai só o host: o caminho da SEFIN leva a chave de acesso."""
    atributos = {"autorizador.servico": servico}
    host = urlsplit(url).hostname if url else None
    if host:
        atributos["server.address"] = host
    with _span(f"autorizador {servico}", SpanKind.CLIENT, atributos) as span:
        yield span


def anotar_cstat(span: Span | None, retorno: etree._Element) -> None:
    """O último `cStat` do retorno: depois do código do lote (104, 128) vem o do documento ou do evento."""
    if span is None:
        return
    codigos = [(e.text or "").strip() for e in retorno.iter("{*}cStat")]
    if codigos and re.fullmatch(r"[0-9]{3,4}", codigos[-1]):
        span.set_attribute("autorizador.cstat", codigos[-1])


def job[**P, R](
    funcao: Callable[P, Coroutine[Any, Any, R]],
) -> Callable[P, Coroutine[Any, Any, R]]:
    """Span de um job do worker, com o nome da função. Cada job começa o próprio trace (ADR 0003)."""
    nome = funcao.__name__

    @wraps(funcao)
    async def com_span(*args: P.args, **kwargs: P.kwargs) -> R:
        with _span(f"job {nome}", SpanKind.CONSUMER, {"job.nome": nome}):
            return await funcao(*args, **kwargs)

    return com_span


def operacao_sql(comando: str) -> str:
    palavra = comando.lstrip().split(None, 1)[0].upper() if comando.strip() else ""
    return palavra if palavra in OPERACOES_SQL else "OUTRO"


def instrumentar_banco(engine: AsyncEngine) -> None:
    """Um span por comando, filho do que estiver aberto. Comando fora de requisição ou job não vira trace solto."""
    if _provedor is None:
        return

    def antes(_c: Any, _cursor: Any, comando: str, _p: Any, execucao: Any, _m: bool) -> None:
        execucao._span_rastreamento = None
        if _provedor is None or not otel.get_current_span().get_span_context().is_valid:
            return
        operacao = operacao_sql(comando)
        execucao._span_rastreamento = _provedor.get_tracer("open_notas_br").start_span(
            f"postgresql {operacao}",
            kind=SpanKind.CLIENT,
            attributes={"db.system.name": "postgresql", "db.operation.name": operacao},
        )

    def depois(_c: Any, _cursor: Any, _comando: str, _p: Any, execucao: Any, _m: bool) -> None:
        if execucao._span_rastreamento is not None:
            execucao._span_rastreamento.end()

    def falhou(contexto: Any) -> None:
        span = getattr(contexto.execution_context, "_span_rastreamento", None)
        if span is not None:
            marcar_erro(span, type(contexto.original_exception).__name__)
            span.end()

    event.listen(engine.sync_engine, "before_cursor_execute", antes)
    event.listen(engine.sync_engine, "after_cursor_execute", depois)
    event.listen(engine.sync_engine, "handle_error", falhou)
