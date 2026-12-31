"""Worker assíncrono (ARQ).

Por que ARQ e não Celery: o projeto já é asyncio de ponta a ponta (FastAPI +
SQLAlchemy async + redis.asyncio). ARQ usa o mesmo event loop e a mesma conexão
Redis, sem broker extra nem processo pool separado. Celery traria pré-fork,
serialização própria e mais uma superfície de configuração sem ganho aqui.

Jobs:

- `ping` — verificação de que a fila é consumida.
- `heartbeat` — batimento a cada 30 s, usado pelo healthcheck do container para
  provar que o worker **processa**, não apenas que o processo está de pé.
- `entregar_webhooks` — retenta as entregas vencidas. O backoff real está no
  registro (`proxima_tentativa`); o cron só define a granularidade.
- `regularizar_nfce_offline` — transmite as NFC-e emitidas em contingência off-line, com reserva por prazo e espera
  crescente (`app.contingencia.regularizacao_nfce`); consulta a chave antes de reenviar o que ficou sem desfecho.
- `regularizar_contingencia_v2` — o mesmo para o resto do que o `/v2` emitiu em contingência: EPEC e FS-DA da NF-e e o
  off-line dos outros modelos (`app.contingencia.regularizacao_v2`).
- `processar_lote` — processa um lote já criado.
- `processar_exportacoes` — exportação de XML em lote (ADR 0025): pega da fila no banco os pedidos livres, com
  trava com dono; a coleta retoma do cursor e a montagem recomeça se o worker cair.
- `expirar_exportacoes` — apaga a cópia (ZIP e manifesto) das exportações vencidas; o XML fiscal fica.
- `processar_importacoes` — importação em lote da NFS-e do `/v2`: emite as linhas confirmadas, uma por vez e em rodízio
  entre os tenants, e apaga o conteúdo das linhas vencidas (`app.importacao.processamento`).
- `avisar_certificados_vencendo` — uma vez por dia, aviso `certificado.vencendo` nos limiares de 30, 15, 7
  e 1 dia (ONB-072); o limiar já avisado não se repete.
- `avisar_prazos_de_contingencia` — a cada 15 min, aviso `contingencia.prazo_proximo`, um por chave.
- `avisar_lacunas_de_numeracao` — uma vez por dia, aviso `numeracao.lacuna` e a contagem de faixas abertas que o
  `/metrics` expõe.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any, ClassVar

from arq import cron
from arq.connections import RedisSettings

from app.core import rastreamento
from app.core.config import get_settings
from app.core.logging import configurar_logging
from app.db.session import dispose_engine
from app.webhooks import avisos  # o import liga o `servico.degradado` ao circuito

logger = logging.getLogger(__name__)

#: Chave de batimento. O healthcheck do worker lê esta chave.
CHAVE_HEARTBEAT = "notasbr:worker:heartbeat"
#: TTL do batimento. Precisa ser maior que o intervalo entre batimentos.
TTL_HEARTBEAT_SEGUNDOS = 120
#: Vagas de job do worker (o padrão do ARQ) e quantas os webhooks ocupam no máximo: as outras ficam para o resto, mesmo
#: com destinos lentos em todas as entregas.
VAGAS_DO_WORKER = 10
RODADAS_DE_WEBHOOK = 5
_rodadas_de_webhook = asyncio.Semaphore(RODADAS_DE_WEBHOOK)


async def ping(ctx: dict[str, Any]) -> str:
    """Job trivial, útil para verificar que a fila está sendo consumida."""
    logger.info("job_ping", extra={"job_id": ctx.get("job_id")})
    return "pong"


async def heartbeat(ctx: dict[str, Any]) -> None:
    """Registra que o worker está processando, com TTL no Redis."""
    redis = ctx["redis"]
    agora = datetime.now(UTC).isoformat()
    await redis.set(CHAVE_HEARTBEAT, agora, ex=TTL_HEARTBEAT_SEGUNDOS)
    logger.debug("worker_heartbeat", extra={"em": agora})


@rastreamento.job
async def entregar_webhooks(ctx: dict[str, Any]) -> dict[str, int]:
    """Entrega as webhooks vencidas.

    Job de fila, e não `POST` dentro da requisição: endpoint do cliente lento não
    pode segurar a resposta da emissão. Com `RODADAS_DE_WEBHOOK` em curso neste worker, sai: a próxima batida pega.
    """
    from app.db.session import obter_sessionmaker_worker
    from app.webhooks.service import processar_pendentes

    if _rodadas_de_webhook.locked():
        logger.warning("job_webhooks_sem_vaga", extra={"rodadas": RODADAS_DE_WEBHOOK})
        return {"entregues": 0, "pendentes": 0, "falhas": 0}
    async with _rodadas_de_webhook, obter_sessionmaker_worker()() as sessao:
        contagem = await processar_pendentes(sessao)
    logger.info("job_webhooks", extra={"contagem": contagem})
    return contagem


@rastreamento.job
async def regularizar_nfce_offline(ctx: dict[str, Any]) -> dict[str, int]:
    """Transmite as NFC-e off-line pendentes (MOC 7.0 Anexo IV §2 e §3: até o fim do 1º dia útil seguinte)."""
    from app.contingencia.regularizacao_nfce import processar_pendentes
    from app.db.session import obter_sessionmaker_worker

    async with obter_sessionmaker_worker()() as sessao:
        contagem = await processar_pendentes(sessao)
    logger.info("job_regularizacao_nfce", extra={"contagem": contagem})
    return contagem


@rastreamento.job
async def regularizar_contingencia_v2(ctx: dict[str, Any]) -> dict[str, int]:
    """Regulariza o que o `/v2` emitiu em contingência com transmissão posterior, fora a NFC-e off-line (ONB-043)."""
    from app.contingencia.regularizacao_v2 import processar_pendentes
    from app.db.session import obter_sessionmaker_worker

    async with obter_sessionmaker_worker()() as sessao:
        contagem = await processar_pendentes(sessao)
    logger.info("job_regularizacao_v2", extra={"contagem": contagem})
    return contagem


@rastreamento.job
async def avisar_certificados_vencendo(ctx: dict[str, Any]) -> dict[str, int]:
    """Enfileira `certificado.vencendo` para os certificados ativos que alcançaram um limiar.

    O relógio vem de `ctx["agora"]` quando o chamador o fornece (teste); no worker é o relógio do sistema.
    """
    from app.db.session import obter_sessionmaker_worker
    from app.webhooks.avisos import avisar_certificados_vencendo as avisar

    async with obter_sessionmaker_worker()() as sessao:
        enfileirados = await avisar(sessao, agora=ctx.get("agora"))
        await sessao.commit()
    logger.info("job_certificados_vencendo", extra={"enfileirados": enfileirados})
    return {"enfileirados": enfileirados}


@rastreamento.job
async def avisar_prazos_de_contingencia(ctx: dict[str, Any]) -> dict[str, int]:
    """`contingencia.prazo_proximo` para o que ainda não chegou ao autorizador e está perto do prazo."""
    from app.db.session import obter_sessionmaker_worker
    from app.webhooks.proativos import avisar_prazos_proximos

    async with obter_sessionmaker_worker()() as sessao:
        enfileirados = await avisar_prazos_proximos(sessao, agora=ctx.get("agora"))
    logger.info("job_prazos_de_contingencia", extra={"enfileirados": enfileirados})
    return {"enfileirados": enfileirados}


@rastreamento.job
async def avisar_lacunas_de_numeracao(ctx: dict[str, Any]) -> dict[str, int]:
    """`numeracao.lacuna` e a contagem das faixas abertas para o `/metrics`."""
    from app.core.redis import obter_redis
    from app.db.session import obter_sessionmaker_worker
    from app.webhooks.proativos import (
        CHAVE_LACUNAS,
        CHAVE_SERIES_COM_ERRO,
        TTL_LACUNAS_SEGUNDOS,
        avisar_lacunas,
    )

    async with obter_sessionmaker_worker()() as sessao:
        enfileirados, abertas, com_erro = await avisar_lacunas(sessao, agora=ctx.get("agora"))
    redis = obter_redis()
    await redis.set(CHAVE_LACUNAS, abertas, ex=TTL_LACUNAS_SEGUNDOS)
    await redis.set(CHAVE_SERIES_COM_ERRO, com_erro, ex=TTL_LACUNAS_SEGUNDOS)
    contagem = {"enfileirados": enfileirados, "abertas": abertas, "series_com_erro": com_erro}
    logger.info("job_lacunas_de_numeracao", extra=contagem)
    return contagem


@rastreamento.job
async def reconciliar_emissao_pendentes(ctx: dict[str, Any]) -> dict[str, int]:
    """Varre faturas paradas em `PROCESSANDO` e conclui as que a SEFAZ já processou.

    A emissão com timeout ambíguo grava o `id_dps` no evento e para. Sem esta varredura a fatura
    fica presa para sempre, mesmo que a nota exista do outro lado.
    """
    from app.db.session import obter_sessionmaker_worker
    from app.nfse import servico as emissao_service
    from app.nfse.factory import montar_adapter

    configuracao = get_settings()
    adapter: Any = montar_adapter(configuracao)
    async with obter_sessionmaker_worker()() as sessao:
        concluidas = await emissao_service.reconciliar_pendentes(
            sessao, adapter=adapter, settings=configuracao
        )
    logger.info("job_reconciliacao_nfse", extra={"concluidas": len(concluidas)})
    return {"concluidas": len(concluidas)}


@rastreamento.job
async def processar_lote(ctx: dict[str, Any], lote_id: str) -> str:
    """Processa um lote criado por `POST /v1/lotes` (status PENDENTE)."""
    import uuid

    from app.batches import service as lote_service
    from app.consumidores import contexto as contexto_consumidor
    from app.core import auditoria
    from app.core.config import get_settings as settings_local
    from app.db.models.ops import BatchJob
    from app.db.models.tenant import Tenant
    from app.db.session import obter_sessionmaker_worker
    from app.nfse.factory import montar_adapter

    configuracao = settings_local()
    # `None` aqui é deliberado: no caminho real quem monta o cliente é o serviço de emissão,
    # com o `AmbienteFiscal` do tenant e o certificado dele. Um cliente montado com `Settings`
    # caía sempre na SEFIN de homologação e sem mTLS (ver app/nfse/factory.py).
    adapter: Any = montar_adapter(configuracao)

    async with obter_sessionmaker_worker()() as sessao:
        job = await sessao.get(BatchJob, uuid.UUID(lote_id))
        if job is None:
            return f"lote {lote_id} não encontrado"
        tenant = await sessao.get(Tenant, job.tenant_id)
        if tenant is None:
            return f"tenant do lote {lote_id} não encontrado"

        # O relatório gravado na criação é a fonte das linhas: o CSV original NÃO
        # é persistido, porque é dado do cliente e não precisa ficar conosco.
        lote = lote_service.linhas_do_job(job)
        # O consumidor que criou o lote volta ao contexto (ADR 0015): a trilha, as faturas e o log do processamento
        # assíncrono ficam atribuídos a ele — o worker não tem requisição de onde tirar isso.
        with contexto_consumidor.usando(job.consumidor_id, job.tenant_id, tenant.consumidor_id):
            try:
                await lote_service.processar(sessao, job, lote, tenant, adapter=adapter)
            except lote_service.LoteJaFinalizado as exc:
                return f"lote {lote_id}: {exc}"
            # Trilha do processamento assíncrono: sem consumidor explícito, `registrar` lê o do contexto acima.
            await auditoria.registrar(
                sessao,
                acao="lote.processar",
                recurso_tipo="lote",
                recurso_id=str(job.id),
                tenant_id=job.tenant_id,
                ator="worker",
                resultado=str(job.status),
            )
            await sessao.commit()
        sucesso, falhas = job.sucesso, job.falhas
    return f"lote {lote_id}: {sucesso} sucesso, {falhas} falha(s)"


@rastreamento.job
async def processar_exportacoes(ctx: dict[str, Any]) -> dict[str, int]:
    """Processa os pedidos de exportação livres na fila (um por vez, até 10 por execução)."""
    from app.db.session import obter_sessionmaker_worker
    from app.exportacao.processamento import processar_fila

    resultados = await processar_fila(obter_sessionmaker_worker(), get_settings())
    logger.info("job_exportacoes", extra={"processadas": len(resultados)})
    return {"processadas": len(resultados)}


@rastreamento.job
async def expirar_exportacoes(ctx: dict[str, Any]) -> dict[str, int]:
    """Apaga a cópia das exportações com prazo vencido."""
    from app.db.session import obter_sessionmaker_worker
    from app.exportacao.processamento import expirar_vencidas

    async with obter_sessionmaker_worker()() as sessao:
        expiradas = await expirar_vencidas(sessao)
    logger.info("job_exportacoes_expiradas", extra={"expiradas": expiradas})
    return {"expiradas": expiradas}


@rastreamento.job
async def processar_importacoes(ctx: dict[str, Any]) -> dict[str, int]:
    """Emite as linhas das importações confirmadas e apaga o conteúdo das vencidas."""
    from app.db.session import obter_sessionmaker_worker
    from app.importacao.processamento import apagar_vencidas, processar_fila

    fabrica = obter_sessionmaker_worker()
    async with fabrica() as sessao:
        vencidas = await apagar_vencidas(sessao)
    linhas = await processar_fila(fabrica, get_settings())
    logger.info("job_importacoes", extra={"linhas": linhas, "vencidas": vencidas})
    return {"linhas": linhas, "vencidas": vencidas}


async def ao_iniciar(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    configurar_logging(settings.log_level, json_output=settings.log_json)
    # Falha alto, como a API: fora de development e test, sem chave-mestra própria o worker não abre cofre nenhum.
    settings.master_key()
    rastreamento.ligar(settings)
    logger.info("worker_iniciado", extra={"ambiente": settings.environment})


async def ao_encerrar(ctx: dict[str, Any]) -> None:
    await avisos.esperar_avisos(avisos.PRAZO_NO_ENCERRAMENTO_S)
    await dispose_engine()
    await asyncio.to_thread(rastreamento.desligar)
    logger.info("worker_encerrado")


class WorkerSettings:
    """Configuração consumida por `arq app.worker.main.WorkerSettings`."""

    functions: ClassVar[list[Any]] = [
        ping,
        entregar_webhooks,
        regularizar_nfce_offline,
        regularizar_contingencia_v2,
        processar_lote,
        reconciliar_emissao_pendentes,
        avisar_certificados_vencendo,
        avisar_prazos_de_contingencia,
        avisar_lacunas_de_numeracao,
        processar_exportacoes,
        expirar_exportacoes,
        processar_importacoes,
    ]
    cron_jobs: ClassVar[list[Any]] = [
        # A cada 30 segundos: comprova processamento, não só processo vivo.
        cron(heartbeat, second={0, 30}, run_at_startup=True),
        # Webhook vencida é retentada a cada 15 s. O backoff real está no registro
        # (`proxima_tentativa`); esta frequência só define a granularidade.
        cron(entregar_webhooks, second=set(range(0, 60, 15)), run_at_startup=True),
        # NFC-e off-line: a cada minuto. A espera real (1, 5, 15, 60 min) e a reserva estão na linha.
        cron(regularizar_nfce_offline, second={20}, run_at_startup=True),
        # Contingência do /v2 (EPEC, FS-DA e off-line dos outros modelos): a cada minuto; espera e reserva na linha.
        cron(regularizar_contingencia_v2, second={40}, run_at_startup=True),
        # A cada 5 minutos: fatura em `PROCESSANDO` acima de 15 min é interrogada na SEFAZ pelo
        # `id_dps` gravado. Antes disso a DPS pode ainda estar em processamento do outro lado.
        cron(reconciliar_emissao_pendentes, minute=set(range(0, 60, 5))),
        # Uma vez por dia (08:00 UTC): o limiar é em dias, e a chave do fato impede aviso repetido.
        cron(avisar_certificados_vencendo, hour={8}, minute={0}, run_at_startup=True),
        # A cada 15 min: a antecedência é de horas, e a chave do fato impede aviso repetido.
        cron(avisar_prazos_de_contingencia, minute={2, 17, 32, 47}, run_at_startup=True),
        # Uma vez por dia (08:10 UTC): a lacuna só conta depois de 24 h.
        cron(avisar_lacunas_de_numeracao, hour={8}, minute={10}, run_at_startup=True),
        # A cada 10 s: pedidos de exportação. O teto do job é maior que o padrão porque a montagem de um ZIP grande
        # não é retomada no meio (ADR 0025); o limite de documentos por pedido limita a duração.
        cron(processar_exportacoes, second={0, 10, 20, 30, 40, 50}, timeout=3600, unique=True),
        # De hora em hora: cópias vencidas apagadas (o download também recusa na hora, sem esperar o cron).
        cron(expirar_exportacoes, minute={5}),
        # A cada 10 s: linhas das importações confirmadas. O laço para bem antes do teto do job e o seguinte continua.
        cron(processar_importacoes, second={5, 15, 25, 35, 45, 55}, unique=True),
    ]
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    on_startup = ao_iniciar
    on_shutdown = ao_encerrar
    keep_result = 3600
    max_tries = 3
    max_jobs = VAGAS_DO_WORKER
    health_check_interval = 30
    # Evita que um job travado bloqueie a fila indefinidamente.
    job_timeout = 300
