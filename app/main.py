"""Aplicação FastAPI.

Pontos de projeto que importam em produção:

1. **A chave-mestra é validada na inicialização.** Se `ENVIRONMENT=production` e
   `MASTER_ENCRYPTION_KEY` estiver ausente ou malformada, a aplicação não sobe.
   Falhar no boot é melhor que falhar no meio de uma emissão fiscal.
2. **`/health` é readiness, `/health/live` é liveness.** Orquestrador precisa
   distinguir "processo vivo" de "pronto para tráfego".
3. **Toda resposta carrega `X-Request-ID`.** Sem isso, correlacionar log de
   emissão com a requisição do parceiro é adivinhação.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from opentelemetry.trace import Span
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from app import documentacao as contrato_publicado
from app.api import documentacao, mcp, porta_do_servico
from app.api.v1 import bpe as bpe_v1
from app.api.v1 import bpe_variantes as bpe_variantes_v1
from app.api.v1 import capacidades, health, rejeicoes
from app.api.v1 import nf3e as nf3e_v1
from app.api.v1.router import router as v1_router
from app.api.v2 import bpe as bpe_v2
from app.api.v2 import nf3e as nf3e_v2
from app.api.v2 import router as v2_router
from app.api.v2.importacoes import declarar_envio
from app.certificates.cofre import ErroCertificado
from app.certificates.service import CertificadoAmbiguo
from app.consumidores.cota import LimiteDoConsumidor
from app.contrato_v2 import calculo_fora_do_laco, processamento
from app.core import marca_simulada, rastreamento, trace
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, problema
from app.core.circuit import CircuitoAberto
from app.core.config import Settings, get_settings, validar_ambiente_de_execucao
from app.core.crypto import ErroDeCriptografia
from app.core.errors import de_http_exception, validacao
from app.core.logging import configurar_logging
from app.core.metrics import ROTA_DESCONHECIDA
from app.core.middleware_corpo import LimiteDoCorpo, declarar_413
from app.core.middleware_ratelimit import problema_de_limite
from app.core.redis import fechar_redis
from app.core.texto_limpo import exigir_texto_limpo
from app.danfe import avisos_do_impresso, fora_do_laco
from app.db.session import dispose_engine
from app.nfse.abrasf204.roteamento import ErroRotaMunicipal
from app.versao import APP_VERSION
from app.webhooks import avisos

logger = logging.getLogger(__name__)

DESCRICAO = """
Motor e microserviço de **documentos fiscais brasileiros**.

Cobre emissão e gestão de NFS-e (padrão nacional), geração local de DANFSe,
apuração de tributos com guias plugáveis e entrega de webhook assinada.

## Isolamento multi-tenant

Toda rota de recurso fiscal exige o header `X-API-Key`. O `tenant_id` é derivado
**exclusivamente** da credencial: nunca de corpo ou query. Uma credencial de um
tenant não alcança dados de outro.

## Estado de prontidão

As integrações com SEFIN/ADN, prefeitura e Serpro são implementadas sobre
adapters com URL base vinda de configuração. Os trechos que dependem de
documentação oficial não verificada estão marcados como **[A VALIDAR]** no
código, no `docs/REFERENCIAS.md` e no README. Nada aqui substitui homologação
oficial.
"""

TAGS_METADATA = [
    {"name": "meta", "description": "Saúde, versão e metadados do serviço."},
    {"name": "tenants", "description": "Contas, credenciais e configuração fiscal."},
    {
        "name": "consumidores",
        "description": (
            "Multiconsumidor (ADR 0015): consumidor → tenant → empresa → estabelecimento, credenciais de "
            "consumidor, vínculos autorizados pelo tenant, relatório de uso e trilha por consumidor."
        ),
    },
    {
        "name": "servicos",
        "description": "Chaves de serviço (`nbs_`): sistema que administra consumidores pela plataforma.",
    },
]

HTTP_500 = 500
#: `X-Request-ID` aceito de quem chama. Ele volta na resposta e vai para o log: fora disto, a API gera o seu.
_REQUEST_ID = re.compile(r"[A-Za-z0-9._:/+=@-]{1,128}")


class MiddlewareRequisicao(BaseHTTPMiddleware):
    """Adiciona `X-Request-ID`, mede duração e registra a requisição."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        recebido = request.headers.get("X-Request-ID", "")
        request_id = recebido if _REQUEST_ID.fullmatch(recebido) else uuid.uuid4().hex
        contexto = trace.iniciar(request.headers.get("traceparent"), request_id=request_id)
        with rastreamento.requisicao(
            request.method, trace_id=contexto.trace_id, pai=contexto.pai
        ) as span:
            if span is not None:
                ids = span.get_span_context()
                contexto = trace.com_span(
                    contexto,
                    trace_id=ids.trace_id,
                    span_id=ids.span_id,
                    amostrado=ids.trace_flags.sampled,
                )
            return await self._conduzir(request, call_next, request_id, contexto, span)

    async def _conduzir(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
        request_id: str,
        contexto: trace.ContextoTrace,
        span: Span | None,
    ) -> Response:
        token = trace.definir(contexto)
        # O 500 de exceção não tratada sai do `ServerErrorMiddleware`, fora deste: o handler de `Exception`
        # (em `criar_app`) lê estes dois valores do estado da requisição para não perder os cabeçalhos.
        request.state.request_id = request_id
        request.state.traceparent = contexto.traceparent()
        try:
            inicio = time.perf_counter()
            try:
                with avisos_do_impresso.coletar() as ausentes:
                    resposta = await call_next(request)
                if ausentes:
                    resposta.headers[avisos_do_impresso.CABECALHO] = (
                        f"campos ausentes no XML: {', '.join(ausentes)}"
                    )
            except Exception:
                duracao = (time.perf_counter() - inicio) * 1000
                logger.exception(
                    "requisicao_falhou",
                    extra={
                        "request_id": request_id,
                        "metodo": request.method,
                        "rota": _rota(request),
                        "duracao_ms": round(duracao, 2),
                        **_quem_agiu(request),
                    },
                )
                # Exceção não tratada vira 500 lá fora: sem esta linha o erro mais grave ficava fora da métrica.
                _observar_metrica(request, HTTP_500, duracao / 1000)
                rastreamento.concluir_requisicao(
                    span, metodo=request.method, rota=_rota(request), status=HTTP_500
                )
                raise
            duracao = (time.perf_counter() - inicio) * 1000
            resposta.headers["X-Request-ID"] = request_id
            resposta.headers["traceparent"] = contexto.traceparent()
            logger.info(
                "requisicao",
                extra={
                    "request_id": request_id,
                    "metodo": request.method,
                    "rota": _rota(request),
                    "status": resposta.status_code,
                    "duracao_ms": round(duracao, 2),
                    **_quem_agiu(request),
                },
            )
            _observar_metrica(request, resposta.status_code, duracao / 1000)
            rastreamento.concluir_requisicao(
                span, metodo=request.method, rota=_rota(request), status=resposta.status_code
            )
            return resposta
        finally:
            trace.restaurar(token)


#: Rótulo de log **e** de métrica quando nenhuma rota casou (404 do roteador, `/painel`): nunca o caminho cru.
ROTA_NAO_CASADA = ROTA_DESCONHECIDA


def _rota(request: Request) -> str:
    """Molde da rota (`/v1/emissoes/{invoice_id}`), não o caminho cru. Serve ao log e à métrica.

    O caminho cru carrega o identificador que o cliente mandou — inclusive o de recurso **de outro consumidor**
    quando ele sonda, e a chave de acesso (com o CNPJ do emitente) nas rotas de documento (ADR 0015, isolamento em
    logs). No log seria dado de cliente; na métrica, cardinalidade sem limite. O `request_id` correlaciona a linha
    com a requisição; o identificador em si não precisa ir para lugar nenhum.

    O molde é o da rota que o roteador casou (`scope["route"]`), não uma troca de texto no caminho: trocar o valor do
    parâmetro no caminho corrompia a rota quando o valor era curto ou igual a um segmento fixo. O FastAPI (0.16x /
    Starlette 1.x) monta o router em vez de copiar as rotas, então a rota guarda o molde **relativo** ao
    `include_router` (`/emissoes/{invoice_id}`, sem o `/v1`) e `/v1/x` e `/v2/x` saíam ambos como `/x`. O prefixo é
    recomposto tirando do caminho da requisição o trecho que o regex da rota casou. Caminho que não casou com rota
    nenhuma sai como `ROTA_NAO_CASADA`.
    """
    rota: Any = request.scope.get("route")
    molde = getattr(rota, "path_format", None)
    if not isinstance(molde, str) or not molde:
        return ROTA_NAO_CASADA
    caminho = request.scope["path"]
    # Trecho local concreto: o molde com os valores que a rota casou. O que vem antes dele no caminho é o prefixo
    # de inclusão. Vale também para a rota que **começa** por parâmetro que atravessa `/` (`/{p:path}` sob `/v1`),
    # onde um regex sem âncora casaria já na primeira `/` e engoliria o prefixo.
    local = molde.format_map({k: str(v) for k, v in request.scope.get("path_params", {}).items()})
    if caminho.endswith(local):
        prefixo = caminho[: len(caminho) - len(local)]
    else:
        # Conversor que muda o texto (`{n:int}` com `007` vira 7): o valor não reconstrói o caminho. Aí o regex da
        # rota, sem o `^`, casa o trecho local (a rota começa por segmento fixo) e o que sobra é o prefixo.
        prefixo = re.sub(rota.path_regex.pattern.removeprefix("^"), "", caminho, count=1)
    return prefixo + molde


def _quem_agiu(request: Request) -> dict[str, str]:
    """Consumidor e tenant que a autenticação resolveu, para a linha de log da requisição.

    O contexto da autenticação vive na tarefa da rota; este middleware fica por fora dela e não o enxerga. O estado da
    requisição é o mesmo dos dois lados — e a linha de resumo é a que mais importa separar por consumidor.
    """
    quem: dict[str, str] = {}
    consumidor = getattr(request.state, "consumidor_id", None)
    if consumidor is not None:
        quem["consumidor_id"] = str(consumidor)
    tenant = getattr(request.state, "tenant_id", None)
    if tenant is not None:
        quem["tenant_id"] = str(tenant)
    return quem


def _observar_metrica(request: Request, status: int, segundos: float) -> None:
    """Contabiliza a requisição **sem** abrir cardinalidade (rótulo de rota: ver `_rota`).

    O próprio `/metrics` fica fora da conta, senão cada scrape polui a série.
    """
    from app.core.metrics import registro

    if request.url.path == "/metrics":
        return
    registro.observar(metodo=request.method, rota=_rota(request), status=status, segundos=segundos)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Inicialização e encerramento do processo."""
    settings = get_settings()
    configurar_logging(settings.log_level, json_output=settings.log_json)

    # Falha alto: em produção, sem chave-mestra não há cofre de certificados.
    settings.master_key()
    settings.master_keys_anteriores()

    if settings.is_production and not settings.admin_api_token.strip():
        logger.warning(
            "admin_api_token_ausente",
            extra={"efeito": "rotas administrativas responderao 503"},
        )

    _verificar_integridade_dos_schemas(settings)
    contrato_publicado.carregar()
    rastreamento.ligar(settings)

    logger.info(
        "servico_iniciado",
        extra={"versao": APP_VERSION, "ambiente": settings.environment},
    )
    try:
        yield
    finally:
        await avisos.esperar_avisos(avisos.PRAZO_NO_ENCERRAMENTO_S)
        await dispose_engine()
        await fechar_redis()
        await asyncio.to_thread(fora_do_laco.encerrar)
        await asyncio.to_thread(calculo_fora_do_laco.encerrar)
        await asyncio.to_thread(rastreamento.desligar)
        logger.info("servico_encerrado")


def criar_app() -> FastAPI:
    """Fábrica da aplicação (testável e reutilizável)."""
    settings = get_settings()

    validar_ambiente_de_execucao(get_settings())

    app = FastAPI(
        title="open_notas_br",
        version=APP_VERSION,
        description=DESCRICAO,
        openapi_tags=TAGS_METADATA,
        license_info={"name": "MIT"},
        lifespan=lifespan,
        # `app.api.documentacao` entrega o arquivo versionado no lugar das rotas nativas.
        openapi_url=None,
        # A telemetria nativa do FastAPI grava `url.path` e `url.query` (a chave de acesso e o CNPJ vão no caminho) e, no
        # log, o valor recusado na validação. Fica desligada, inclusive pela variável de ambiente dela; os spans deste
        # serviço são os de `app.core.rastreamento`.
        telemetry={"tracing": False, "metrics": False, "logs": False, "auto_configure": False},
        # Antes de qualquer dependência de rota: texto que o XML e o PostgreSQL recusam não passa da entrada.
        dependencies=[Depends(exigir_texto_limpo)],
    )
    # O gerador do contrato: só os scripts e o CI o chamam, para gravar e conferir o arquivo versionado.
    gerar_openapi = app.openapi
    app.openapi = lambda: avisos_do_impresso.declarar_no_openapi(  # type: ignore[method-assign]
        declarar_413(declarar_envio(gerar_openapi()))
    )

    # Rate limit por tenant. **Registrado sempre**; o próprio middleware não faz nada quando
    # `RATE_LIMIT_HABILITADO=false` (o padrão). Antes desta linha o middleware existia e nunca era
    # instalado: a flag ligava algo que ninguém executava — proteção que só existia no nome.
    #
    # A ordem importa: `MiddlewareRequisicao` é adicionado depois e fica por fora, então uma
    # requisição barrada com 429 ainda ganha `X-Request-ID` e entra no log e nas métricas.
    from app.core.middleware_ratelimit import MiddlewareRateLimit
    from app.core.ratelimit import ArmazenamentoRedis

    # Mais interno que os outros: o 413 ainda ganha `X-Request-ID`, entra na métrica e conta na cota.
    app.add_middleware(LimiteDoCorpo)
    app.add_middleware(MiddlewareRateLimit, settings=settings, armazenamento=ArmazenamentoRedis())

    app.add_middleware(MiddlewareRequisicao)

    origens = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origens,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", avisos_do_impresso.CABECALHO],
    )

    # Antes de qualquer rota de `/v1/admin`.
    porta_do_servico.instalar(app)
    # Health no root (usado pelo healthcheck do container) e também sob /v1.
    app.include_router(health.router)
    # BP-e antes do agregado do v1: rota genérica de lá nunca captura `/v1/bpe/...`.
    app.include_router(bpe_v1.router, prefix="/v1")
    app.include_router(bpe_variantes_v1.router_tm, prefix="/v1")
    app.include_router(bpe_variantes_v1.router_ta, prefix="/v1")
    # NF3e antes do agregado do v1: rota genérica de lá nunca captura `/v1/nf3e/...`.
    app.include_router(nf3e_v1.router, prefix="/v1")
    app.include_router(v1_router, prefix="/v1")
    app.include_router(capacidades.router, prefix="/v1")
    app.include_router(rejeicoes.router, prefix="/v1")
    app.include_router(documentacao.router)
    app.include_router(mcp.router)
    # Contrato v2 (ONB-002): aditivo; o v1 continua funcionando para quem o usa.
    # BP-e com motor próprio: as rotas literais `/v2/bpe/...` precisam vir antes das genéricas `/{modelo}`.
    app.include_router(bpe_v2.router, prefix="/v2")
    app.include_router(bpe_v2.router_tm, prefix="/v2")
    app.include_router(bpe_v2.router_ta, prefix="/v2")
    # NF3e com motor próprio: as rotas literais `/v2/nf3e/...` precisam vir antes das genéricas `/{modelo}`.
    app.include_router(nf3e_v2.router, prefix="/v2")
    app.include_router(v2_router, prefix="/v2")

    # Painel web: mesma origem da API, sem build de frontend. `html=True` serve `index.html` na raiz.
    # Fora de `/v1` de propósito: a UI não é contrato de integração e pode evoluir sem versionar a API.
    app.mount(
        "/painel",
        StaticFiles(directory=str(Path(__file__).parent / "painel"), html=True),
        name="painel",
    )

    @app.get("/metrics", include_in_schema=False, tags=["meta"])
    async def metricas(
        settings: Annotated[Settings, Depends(get_settings)],
        authorization: Annotated[str | None, Header()] = None,
    ) -> Response:
        """Exposição no formato do Prometheus (text/plain; version=0.0.4).

        Fora do OpenAPI (`include_in_schema=False`): não é contrato de integração de cliente,
        é superfície de scraping. Sem rótulo de tenant e com rota em template — ver
        `app/core/metrics.py`.

        Com `METRICAS_TOKEN`, exige `Authorization: Bearer <token>`. Sem ele, só responde em development e test: nos
        outros ambientes a rota não existe (404), para a operação não ficar aberta por esquecimento.
        """
        if settings.metricas_token:
            esperado = f"Bearer {settings.metricas_token}".encode()
            if not secrets.compare_digest((authorization or "").encode(), esperado):
                raise HTTPException(
                    status_code=401,
                    detail="credencial inválida",
                    headers={"WWW-Authenticate": "Bearer"},
                )
        elif not settings.is_development:
            raise HTTPException(status_code=404)
        from app.core.metrics import FAIXAS_SEGUNDOS, registro
        from app.core.redis import obter_redis
        from app.nfse.resiliencia import registro_padrao
        from app.worker.main import CHAVE_HEARTBEAT

        corpo = registro.renderizar()

        # Batimento do worker como gauge 0/1: permite alertar "worker parado" sem polling.
        try:
            vivo = 1 if await obter_redis().get(CHAVE_HEARTBEAT) else 0
        except Exception:  # Redis fora já aparece na série de requisições e em /health
            vivo = 0
        corpo += "# HELP opennotas_worker_batimento 1 se o worker escreveu batimento recente.\n"
        corpo += "# TYPE opennotas_worker_batimento gauge\n"
        corpo += f"opennotas_worker_batimento {vivo}\n"

        # Estado dos circuitos: cardinalidade limitada por (operação x autorizador), nunca por
        # tenant. Lista vazia = nada foi chamado ainda, não "tudo saudável".
        from app.api.v1.observabilidade import CODIGO_DO_ESTADO
        from app.core.circuit import Estado

        corpo += "# HELP opennotas_circuito_estado Estado do circuito (0 fechado, 1 meio-aberto, 2 aberto).\n"
        corpo += "# TYPE opennotas_circuito_estado gauge\n"
        for nome, estado in sorted(registro_padrao.estados().items()):
            corpo += f'opennotas_circuito_estado{{circuito="{nome}"}} {CODIGO_DO_ESTADO[Estado(estado)]}\n'
        corpo += "# HELP opennotas_circuito_empresas_paradas Empresas com o circuito próprio fora de fechado.\n"
        corpo += "# TYPE opennotas_circuito_empresas_paradas gauge\n"
        for nome, quantas in sorted(registro_padrao.empresas_paradas().items()):
            corpo += f'opennotas_circuito_empresas_paradas{{circuito="{nome}"}} {quantas}\n'

        # Estado do banco: DLQ por status e faturas em voo. Duas agregações baratas, com cache de
        # 5 s para o scrape de 15 s não virar carga no banco.
        from sqlalchemy import func, select

        from app.core.metrics import renderizar_estado
        from app.db.models.dlq import ItemDLQ
        from app.db.models.enums import StatusFatura
        from app.db.models.invoice import Invoice
        from app.db.models.tenant import Tenant
        from app.db.session import obter_sessionmaker

        agora = time.monotonic()
        estado_banco: tuple[float, dict[str, int], int, int] | None = getattr(
            app.state, "metricas_estado", None
        )
        if estado_banco is None or agora - estado_banco[0] > 5.0:
            dlq: dict[str, int] = {}
            pendentes = por_registrar = 0
            try:
                async with obter_sessionmaker()() as sessao:
                    resultado = await sessao.execute(
                        select(ItemDLQ.status, func.count()).group_by(ItemDLQ.status)
                    )
                    dlq = {str(status): int(quantidade) for status, quantidade in resultado}
                    pendentes = int(
                        await sessao.scalar(
                            select(func.count()).where(Invoice.status == StatusFatura.PROCESSANDO)
                        )
                        or 0
                    )
                    por_registrar = int(
                        await sessao.scalar(
                            select(func.count()).where(Tenant.revogacoes_a_registrar.is_not(None))
                        )
                        or 0
                    )
            except Exception:  # banco fora já aparece em /health; métrica não derruba o scrape
                logger.warning("metricas_estado_indisponivel")
            estado_banco = (agora, dlq, pendentes, por_registrar)
            app.state.metricas_estado = estado_banco
        corpo += renderizar_estado(
            dlq=estado_banco[1],
            pendentes=estado_banco[2],
            revogacoes_por_registrar=estado_banco[3],
        )

        from app.core.metrics import renderizar_avisos
        from app.webhooks import proativos

        avisos_estado = getattr(app.state, "metricas_avisos", None)
        if avisos_estado is None or agora - avisos_estado[0] > 5.0:
            certificados: dict[int, int] = {}
            contingencia: dict[tuple[str, str], int] = {}
            try:
                async with obter_sessionmaker()() as sessao:
                    certificados, contingencia = await proativos.contar_estado(sessao)
            except Exception:
                logger.warning("metricas_avisos_indisponivel")
            avisos_estado = (agora, certificados, contingencia)
            app.state.metricas_avisos = avisos_estado
        da_rodada: list[int | None] = [None, None]
        for posicao, chave in enumerate((proativos.CHAVE_LACUNAS, proativos.CHAVE_SERIES_COM_ERRO)):
            try:
                contadas = await obter_redis().get(chave)
                da_rodada[posicao] = None if contadas is None else int(contadas)
            except Exception:  # Redis fora já aparece em /health
                logger.warning("metricas_lacunas_indisponivel")
        corpo += renderizar_avisos(
            certificados=avisos_estado[1],
            contingencia=avisos_estado[2],
            lacunas=da_rodada[0],
            series_com_erro=da_rodada[1],
            avisos_perdidos=avisos.perdidos(),
        )

        # Faixas expostas como comentário: o bucket é contrato do histograma, e quem consulta
        # precisa saber os limites sem abrir o código.
        corpo += f"# faixas_segundos {','.join(f'{f:g}' for f in FAIXAS_SEGUNDOS)}\n"

        return Response(content=corpo, media_type="text/plain; version=0.0.4; charset=utf-8")

    async def _responder(
        request: Request,
        status: int,
        corpo: dict[str, Any],
        cabecalhos: dict[str, str] | None = None,
    ) -> JSONResponse:
        """Saída única dos problemas: no `/v2`, todos dizem se o pedido pode ter sido processado (ONB-080); no `/v1`, o
        de documento simulado diz que é simulação (ONB-070)."""
        await processamento.declarar(request, corpo, status=status)
        if marca_simulada.algum():
            corpo["simulada"] = True
        return JSONResponse(
            status_code=status,
            content=corpo,
            headers=cabecalhos,
            media_type="application/problem+json",
        )

    @app.exception_handler(ErroDeCliente)
    async def _erro_de_cliente(request: Request, exc: ErroDeCliente) -> JSONResponse:
        """Erro de cliente com `codigo` estável no corpo (catálogo único).

        O status vem do catálogo, nunca de default da rota: 403 escopo, 422 dado/pré-requisito do tenant,
        409 representação bloqueada, 501 capacidade ausente. Código e `proxima_acao` vão no corpo para o
        ERP decidir entre "não chame de novo" e "tente de novo" sem interpretar mensagem.
        """
        corpo = problema(exc.codigo, detalhe=exc.detalhe, instancia=request.url.path, **exc.extras)
        espera = None if exc.retry_after is None else {"Retry-After": str(exc.retry_after)}
        return await _responder(request, corpo.status, corpo.para_dict(), espera)

    @app.exception_handler(LimiteDoConsumidor)
    async def _limite_do_consumidor(request: Request, exc: LimiteDoConsumidor) -> JSONResponse:
        """Cota do consumidor (contada depois da autenticação): o mesmo 429/503 do middleware de rate limit."""
        corpo = problema_de_limite(exc.resultado, alcance=exc.alcance)
        return await _responder(request, corpo["status"], corpo, exc.resultado.cabecalhos())

    @app.exception_handler(ErroRotaMunicipal)
    async def _rota_municipal(request: Request, exc: ErroRotaMunicipal) -> JSONResponse:
        """NFS-e de rota municipal sem emissor utilizável: código estável do catálogo, com a pendência.

        Cada `CodigoRotaMunicipal` existe com o mesmo valor em `CodigoErro`. A `pendencia` vai no corpo
        porque é o que o operador precisa fazer (registrar o município, homologar, cadastrar credencial).
        """
        corpo = problema(
            CodigoErro(exc.codigo.value),
            detalhe=exc.motivo,
            instancia=request.url.path,
            pendencia=exc.pendencia,
        )
        return await _responder(request, corpo.status, corpo.para_dict())

    @app.exception_handler(CircuitoAberto)
    async def _circuito_aberto(request: Request, exc: CircuitoAberto) -> JSONResponse:
        """Serviço externo fora do ar: 503 com `Retry-After`, não 500.

        500 diz "erro do servidor" e o cliente tende a tentar de novo imediatamente, o
        que piora a fila. 503 + `Retry-After` diz o que fazer: espere.
        """
        return await _responder(
            request,
            503,
            {
                "type": "https://opennotas.dev/errors/circuito-aberto",
                "title": "Serviço fiscal indisponível",
                "status": 503,
                "detail": (
                    "o autorizador está com o circuito aberto após falhas consecutivas; "
                    f"tente em {exc.retry_after_s:.0f}s"
                ),
                "origem": "SEFAZ",
                "retryable": True,
            },
            {"Retry-After": str(max(1, int(exc.retry_after_s)))},
        )

    @app.exception_handler(CertificadoAmbiguo)
    async def _certificado_ambiguo(request: Request, exc: CertificadoAmbiguo) -> JSONResponse:
        """Dois ou mais A1 ativos: 409 do catálogo, não 500.

        É estado a resolver pelo operador (ativar um só). Antes só a rota de NFS-e tratava; nas rotas que
        assinam ou abrem o transporte mTLS a exceção virava erro de servidor sem instrução de correção.
        """
        corpo = problema(
            CodigoErro.CERTIFICADO_AMBIGUO, detalhe=str(exc), instancia=request.url.path
        )
        return await _responder(request, corpo.status, corpo.para_dict())

    @app.exception_handler(ErroCertificado)
    async def _certificado_invalido(request: Request, exc: ErroCertificado) -> JSONResponse:
        """Certificado vencido ou ilegível é 422, não 500.

        Sem isto, `abrir_para_uso` levantando `ErroCertificado` virava erro de servidor — e o lojista
        não tinha como saber que o problema era o certificado dele.

        Quando a exceção carrega `codigo`, o corpo usa o catálogo (`app/core/catalogo_erros.py`) e ganha
        `codigo` + `proxima_acao`; o caso concreto do vencido tem código próprio, distinto de "ilegível".
        """
        codigo = getattr(exc, "codigo", None)
        if codigo:
            corpo = problema(CodigoErro(codigo), detalhe=str(exc), instancia=request.url.path)
            return await _responder(request, corpo.status, corpo.para_dict())
        return await _responder(
            request,
            422,
            {
                "type": "https://opennotas.dev/errors/certificado",
                "title": "Certificado A1 inválido",
                "status": 422,
                "detail": str(exc),
                "origem": "CERTIFICADO",
                "retryable": False,
            },
        )

    @app.exception_handler(ErroDeCriptografia)
    async def _envelope_ilegivel(request: Request, exc: ErroDeCriptografia) -> JSONResponse:
        """Envelope selado com outra chave-mestra (ou corrompido) é 422, não 500.

        Acontece em restauração de backup em outro ambiente e em troca de chave sem re-selar. É
        problema de configuração do tenant: erro de servidor esconderia a instrução de correção.
        """
        logger.error(
            "envelope_ilegivel",
            extra={"rota": _rota(request), "tipo": type(exc).__name__},
        )
        return await _responder(
            request,
            422,
            {
                "type": "https://opennotas.dev/errors/criptografia",
                "title": "Credencial selada ilegível",
                "status": 422,
                "detail": (
                    "não foi possível abrir a credencial selada deste tenant; "
                    "se a chave-mestra foi trocada ou o banco restaurado de outro ambiente, "
                    "recadastre a credencial que esta operação usa (certificado A1, segredo de webhook, CSC, registro do "
                    "transportador ou credencial municipal)"
                ),
                "origem": "CRIPTOGRAFIA",
                "retryable": False,
            },
        )

    @app.exception_handler(RequestValidationError)
    async def _validacao_rfc7807(request: Request, exc: RequestValidationError) -> JSONResponse:
        """Erro de validação também em problem+json — **preservando `detail` como lista**.

        Até aqui o 422 saía como `application/json` do handler padrão do FastAPI, enquanto 401,
        404, 405 e 409 saíam como `application/problem+json`: o cliente tinha de tratar dois
        formatos de erro. Medido em container antes da correção.

        O campo `detail` mantém a lista de `loc`/`msg`/`type`, porque cliente existente lê isso; os campos RFC 7807
        entram ao lado.

        Só esses três saem. O `input` do Pydantic devolveria o que veio: CPF, nome, senha ou CSRT, e em campo
        faltando o **corpo inteiro**, que `SecretStr` não mascara (ONB-073). `ctx` pode repetir o valor.
        """
        erros = [{k: erro[k] for k in ("loc", "msg", "type")} for erro in exc.errors()]
        problema = validacao("requisição inválida: confira os campos enviados").para_dict()
        problema["detail"] = erros
        problema["errors"] = erros
        return await _responder(request, 422, problema)

    @app.exception_handler(Exception)
    async def _erro_interno(request: Request, exc: Exception) -> JSONResponse:
        """500 de exceção não tratada, no formato do catálogo e **com** `X-Request-ID` e `traceparent`.

        O middleware de requisição mede, loga e relança; a resposta sai do `ServerErrorMiddleware`, que fica
        por fora dele e não passa pelo trecho que põe os cabeçalhos. Sem este handler o 500 era um texto puro
        sem como correlacionar com o log. O texto da exceção nunca vai para o corpo.
        """
        cabecalhos = {
            nome: valor
            for nome, valor in (
                ("X-Request-ID", getattr(request.state, "request_id", None)),
                ("traceparent", getattr(request.state, "traceparent", None)),
            )
            if valor
        }
        corpo = de_http_exception(HTTP_500, "Erro interno do servidor").para_dict()
        processamento.declarar_sem_prova(
            request.method, request.scope["path"], corpo, status=HTTP_500
        )
        return JSONResponse(
            status_code=HTTP_500,
            content=corpo,
            headers=cabecalhos,
            media_type="application/problem+json",
        )

    @app.exception_handler(StarletteHTTPException)
    async def _erro_rfc7807(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """Erros HTTP no formato RFC 7807, sem quebrar contrato existente.

        O corpo ganha `type`/`title`/`origem`/`retryable`, mas **mantém `detail`**:
        todo cliente que já lê `{"detail": ...}` continua funcionando. O status
        também é preservado — mudar status seria breaking change (P5).

        Os headers originais são repassados: `WWW-Authenticate`, `Retry-After` e
        `Allow` carregam informação que o cliente precisa (ex.: 405 e 429).
        """
        problema = de_http_exception(exc.status_code, exc.detail).para_dict()
        return await _responder(request, exc.status_code, problema, dict(exc.headers or {}))

    return app


app = criar_app()


def _verificar_integridade_dos_schemas(settings: Settings) -> None:
    """Confere o manifesto SHA-256 dos XSD no boot (§84).

    O módulo `app/core/schemas.py` declara no docstring que o hash é conferido "no carregamento" — e
    não era: nada chamava `verificar`. Resultado: a verificação existia, tinha 13 testes, rodava no gate
    (desde §83)... e o processo subia sem olhar. Aqui ela passa a acontecer de fato.

    **WARN por padrão, STRICT só por escolha.** O próprio módulo documenta por que não aborta: nem todo
    schema tem procedência oficial confirmada, e derrubar a API por um schema secundário trocaria risco
    de integridade por risco de indisponibilidade. Em STRICT, o erro sobe e o processo não inicia — para
    quem exige essa garantia.
    """
    from app.core.schemas import (
        MANIFESTO_PADRAO,
        ErroDeIntegridade,
        ModoVerificacao,
        carregar_manifesto,
        raiz_schemas,
        verificar,
    )

    modo = ModoVerificacao.STRICT if settings.xsd_integridade_strict else ModoVerificacao.WARN
    try:
        manifesto = carregar_manifesto(MANIFESTO_PADRAO)
        # Manifesto ausente é estado válido (verificação desligada) — `carregar_manifesto` devolve {}.
        if not manifesto:
            logger.warning(
                "xsd_sem_manifesto",
                extra={"caminho": str(MANIFESTO_PADRAO), "efeito": "integridade nao verificada"},
            )
            return
        # `raiz_schemas()`: no wheel não existe `tests/`. A checagem silenciosa num caminho inexistente
        # daria "integridade ok" sem verificar nada — pior que não verificar.
        verificar(raiz_schemas(), manifesto, modo=modo)
    except ErroDeIntegridade:
        logger.error("xsd_integridade_falhou", extra={"modo": modo.value})
        raise
