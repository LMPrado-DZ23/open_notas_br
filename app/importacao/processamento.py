"""Emissão das importações confirmadas, no worker: uma linha por vez, em rodízio entre os tenants.

**A fila** é a própria tabela. `pegar_proxima` escolhe a importação livre do tenant atendido há mais tempo, com
`FOR UPDATE SKIP LOCKED` e trava com dono: a empresa com mil linhas cede a vez a cada linha.

**A linha** é emitida pela função da rota unitária do `/v2`, com a `referencia` como `Idempotency-Key`. É ela que
garante uma nota só: o registro do documento vai ao banco **antes** da rede. Por isso a queda do worker em qualquer ponto
é resolvida repetindo a linha: se o registro existe, a emissão devolve o que há, sem reenviar; se não existe, nada saiu.

**O desfecho** é o que está gravado, e não a exceção:

- há documento desta referência com este conteúdo: a linha está `enviada`, autorizada ou não. Se ele ficou incerto, a
  reconsulta e o varredor decidem; a linha não volta à fila;
- não há documento e a recusa é definitiva: `nao_emitida`, com o motivo;
- não há documento e a causa passa (cota, trava, falha interna): a linha espera e tenta de novo. Só a falha que não é
  de cota gasta tentativa.

Depois de a autoridade não responder, a importação espera `importacao_pausa_segundos`: uma queda dela não pode levar
o arquivo inteiro a `erro_envio`.
"""

from __future__ import annotations

import asyncio
import logging
import time
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Final

from fastapi import Response
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased
from sqlalchemy.orm.attributes import set_committed_value

from app.api.deps import consumidor_ativo
from app.api.v2.nfse import emitir_nfse_v2, hash_do_pedido
from app.api.v2.nfse_municipal import emitir_nfse_municipal_v2
from app.certificates.cofre import ErroCertificado
from app.consumidores import contexto as contexto_consumidor
from app.consumidores.service import vinculo_vigente
from app.contrato_v2.nfse import PedidoNfseV2In
from app.contrato_v2.nfse_municipal import PedidoNfseMunicipalV2In
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, definicao
from app.core.config import Settings
from app.core.cota_emissao import COTA_PADRAO, EmissaoCota
from app.core.transmissao import exigir_escopo_de_emissao
from app.db.models.consumidor import VinculoConsumidor
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import StatusTenant
from app.db.models.importacao import Importacao, ImportacaoLinha
from app.db.models.tenant import Tenant
from app.importacao.colunas import ErroDaLinha, erro
from app.importacao.servico import Contexto, erros_do_contrato, montar_pedido
from app.nfse.abrasf204.driver import TransporteSoapAbrasf
from app.nfse.abrasf204.transporte import TransporteAbrasfDoTenant
from app.tenants.service import TenantSuspenso

logger = logging.getLogger(__name__)

#: O laço para de pegar linha nova depois disto; o cron seguinte continua. Folga para a última caber no teto do job.
ORCAMENTO_S: Final = 120.0
#: A espera destes é da cota, não da linha: não gastam tentativa.
_DE_COTA: Final = frozenset({CodigoErro.COTA_EXCEDIDA, CodigoErro.LIMITADOR_INDISPONIVEL})
#: A autoridade não respondeu: a próxima linha espera.
_DE_QUEDA: Final = frozenset({CodigoErro.AUTORIZADOR_INACESSIVEL, CodigoErro.AUTORIZADOR_TIMEOUT})
#: Jobs de importação ao mesmo tempo por processo do worker: as outras vagas ficam para webhook, contingência e o resto.
MAX_SIMULTANEOS: Final = 3
_em_curso = 0
FALHA_INTERNA: Final = "falha interna repetida ao emitir a linha; nada foi enviado"

FabricaDeTransporte = Callable[[AsyncSession, uuid.UUID], TransporteSoapAbrasf]


@dataclass(frozen=True, slots=True)
class Vez:
    """A linha pega e a trava de quem a pegou (o objeto ORM não atravessa os commits da emissão)."""

    importacao_id: uuid.UUID
    tenant_id: uuid.UUID
    consumidor_id: uuid.UUID | None
    vinculo_id: uuid.UUID | None
    contexto: Contexto
    linha_id: uuid.UUID
    referencia: str
    hash_pedido: str
    celulas: dict[str, str]
    tentativas: int
    processador: uuid.UUID


@dataclass(frozen=True, slots=True)
class Desfecho:
    #: `None`: a linha continua na fila.
    situacao: str | None
    erros: tuple[ErroDaLinha, ...] = ()
    espera_s: int = 0
    conta_tentativa: bool = True


# ------------------------------------------------------------------------------------------- fila


async def pegar_proxima(db: AsyncSession, settings: Settings) -> Vez | None:
    """A próxima linha do tenant que espera há mais tempo, com a trava gravada. Faz commit.

    O tenant com uma importação em emissão agora não ocupa outra vaga.
    A importação sem linha na fila é concluída aqui, e a busca continua.
    """
    outra = aliased(Importacao)
    ultima_do_tenant = (
        select(func.max(outra.atendida_em))
        .where(outra.tenant_id == Importacao.tenant_id)
        .scalar_subquery()
    )
    tenant_em_emissao = (
        select(outra.id)
        .where(outra.tenant_id == Importacao.tenant_id, outra.travada_ate >= func.now())
        .exists()
    )
    while True:
        importacao = await db.scalar(
            select(Importacao)
            .where(
                Importacao.estado == "confirmada",
                # As duas: só a condição da própria linha é reavaliada quando outro worker a travou entre o retrato
                # da consulta e o bloqueio dela; a subconsulta continua com o retrato antigo.
                or_(Importacao.travada_ate.is_(None), Importacao.travada_ate < func.now()),
                ~tenant_em_emissao,
                or_(Importacao.retomar_em.is_(None), Importacao.retomar_em <= func.now()),
            )
            .order_by(ultima_do_tenant.asc().nulls_first(), Importacao.confirmada_em, Importacao.id)
            .limit(1)
            .with_for_update(skip_locked=True, of=Importacao)
        )
        if importacao is None:
            await db.commit()
            return None
        linha = await db.scalar(
            select(ImportacaoLinha)
            .where(
                ImportacaoLinha.importacao_id == importacao.id,
                ImportacaoLinha.situacao == "na_fila",
            )
            .order_by(ImportacaoLinha.linha)
            .limit(1)
        )
        if linha is None:
            await _concluir(db, importacao, settings)
            continue
        importacao.processador = uuid.uuid4()
        importacao.travada_ate = func.now() + timedelta(seconds=settings.importacao_trava_segundos)
        importacao.atendida_em = func.now()
        importacao.retomar_em = None
        vez = Vez(
            importacao_id=importacao.id,
            tenant_id=importacao.tenant_id,
            consumidor_id=importacao.consumidor_id,
            vinculo_id=importacao.vinculo_id,
            contexto=Contexto.de(importacao),
            linha_id=linha.id,
            referencia=str(linha.referencia),
            hash_pedido=str(linha.hash_pedido),
            celulas=dict(linha.celulas or {}),
            tentativas=linha.tentativas,
            processador=importacao.processador,
        )
        await db.commit()
        return vez


async def _concluir(db: AsyncSession, importacao: Importacao, settings: Settings) -> None:
    importacao.estado = "concluida"
    importacao.concluida_em = func.now()
    importacao.expira_em = func.now() + timedelta(hours=settings.importacao_retencao_horas)
    importacao.processador = None
    importacao.travada_ate = None
    with contexto_consumidor.usando(importacao.consumidor_id, importacao.tenant_id):
        await auditoria.registrar(
            db,
            acao="importacao.concluir",
            recurso_tipo="importacao",
            recurso_id=str(importacao.id),
            tenant_id=importacao.tenant_id,
            ator="worker",
            resultado="concluida",
            detalhe={"modelo": importacao.modelo, "itens": importacao.validas},
        )
    await db.commit()


async def _soltar(db: AsyncSession, vez: Vez, desfecho: Desfecho) -> bool:
    """Grava o desfecho da linha e solta a trava, **se** ela ainda é deste processador."""
    minha = await db.scalar(
        select(Importacao)
        .where(Importacao.id == vez.importacao_id, Importacao.processador == vez.processador)
        .with_for_update()
    )
    if minha is None:
        await db.commit()
        logger.info("importacao_trava_perdida", extra={"importacao_id": str(vez.importacao_id)})
        return False
    valores: dict[str, object] = {}
    if desfecho.situacao is not None:
        valores |= {"situacao": desfecho.situacao, "erros": [dict(e) for e in desfecho.erros]}
    elif desfecho.conta_tentativa:
        valores["tentativas"] = vez.tentativas + 1
    if valores:
        await db.execute(
            update(ImportacaoLinha).where(ImportacaoLinha.id == vez.linha_id).values(valores)
        )
    minha.processador = None
    minha.travada_ate = None
    if desfecho.espera_s:
        minha.retomar_em = func.now() + timedelta(seconds=desfecho.espera_s)
    await db.commit()
    return True


# ------------------------------------------------------------------------------------------- emissão


async def _tenant_da_vez(db: AsyncSession, vez: Vez) -> Tenant:
    """O tenant com a credencial de quem confirmou, conferida **agora**: o acesso pode ter acabado desde então."""
    tenant = await db.get(Tenant, vez.tenant_id)
    if tenant is None or tenant.status is not StatusTenant.ATIVO:
        raise TenantSuspenso("conta suspensa")
    if vez.vinculo_id is None:
        await consumidor_ativo(db, tenant.consumidor_id)
    else:
        vinculo = await db.scalar(
            select(VinculoConsumidor).where(
                VinculoConsumidor.id == vez.vinculo_id, vinculo_vigente()
            )
        )
        if vinculo is None:
            raise TenantSuspenso("acesso do vínculo revogado ou vencido")
        await consumidor_ativo(db, vinculo.consumidor_id)
        set_committed_value(tenant, "api_key_escopos", list(vinculo.escopos))
        set_committed_value(tenant, "api_key_prefix", vinculo.chave_prefixo)
    exigir_escopo_de_emissao(tenant)
    return tenant


async def _emitir(
    db: AsyncSession,
    vez: Vez,
    tenant: Tenant,
    pedido: PedidoNfseV2In,
    settings: Settings,
    cota: EmissaoCota,
    transporte: FabricaDeTransporte,
) -> None:
    if isinstance(pedido, PedidoNfseMunicipalV2In):
        await emitir_nfse_municipal_v2(
            pedido,
            Response(),
            idempotency_key=vez.referencia,
            tenant=tenant,
            db=db,
            settings=settings,
            cota=cota,
            transporte=transporte(db, tenant.id),
        )
        return
    await emitir_nfse_v2(
        pedido,
        Response(),
        idempotency_key=vez.referencia,
        tenant=tenant,
        db=db,
        settings=settings,
        cota=cota,
    )


def _nao_emitida(codigo: CodigoErro | str, motivo: str) -> Desfecho:
    return Desfecho("nao_emitida", (erro(codigo, None, motivo),))


def _da_falha(exc: Exception, vez: Vez, settings: Settings) -> Desfecho:
    """O desfecho da falha que não deixou documento."""
    if isinstance(exc, TenantSuspenso):
        return _nao_emitida(CodigoErro.IMPORTACAO_LINHA_NAO_EMITIDA, str(exc))
    if isinstance(exc, ErroCertificado):
        return _nao_emitida(exc.codigo or CodigoErro.CERTIFICADO_AUSENTE, str(exc))
    if isinstance(exc, ErroDeCliente):
        if exc.codigo in _DE_COTA:
            return Desfecho(None, espera_s=exc.retry_after or 1, conta_tentativa=False)
        if not definicao(exc.codigo).retryable:
            return Desfecho("nao_emitida", tuple(erros_do_contrato(exc)))
    if vez.tentativas + 1 >= settings.importacao_max_tentativas:
        return _nao_emitida(CodigoErro.IMPORTACAO_LINHA_NAO_EMITIDA, FALHA_INTERNA)
    return Desfecho(None, espera_s=settings.importacao_pausa_segundos)


async def _tentar(
    db: AsyncSession,
    vez: Vez,
    settings: Settings,
    cota: EmissaoCota,
    transporte: FabricaDeTransporte,
) -> Desfecho:
    falha: Exception | None = None
    try:
        tenant = await _tenant_da_vez(db, vez)
        pedido, erros = montar_pedido(vez.contexto, vez.celulas)
        if pedido is None:
            return Desfecho("nao_emitida", tuple(erros))
        if hash_do_pedido(pedido) != vez.hash_pedido:
            return _nao_emitida(
                CodigoErro.IMPORTACAO_HASH_DIVERGENTE,
                "o pedido montado agora não é o que a prévia mostrou; envie o arquivo de novo",
            )
        await _emitir(db, vez, tenant, pedido, settings, cota, transporte)
    except Exception as exc:
        # Qualquer falha: o que decide é o que ficou gravado, conferido abaixo.
        falha = exc
        if not isinstance(exc, ErroDeCliente | ErroCertificado | TenantSuspenso):
            # Sem a mensagem: a do banco e a do validador citam o conteúdo da linha.
            logger.error(
                "importacao_linha_erro",
                extra={
                    "importacao_id": str(vez.importacao_id),
                    "tipo": type(exc).__name__,
                    "onde": "".join(traceback.format_tb(exc.__traceback__)),
                },
            )
    await db.rollback()
    if await _tem_documento(db, vez):
        caiu = isinstance(falha, ErroDeCliente) and falha.codigo in _DE_QUEDA
        return Desfecho("enviada", espera_s=settings.importacao_pausa_segundos if caiu else 0)
    if falha is None:
        logger.error("importacao_sem_documento", extra={"importacao_id": str(vez.importacao_id)})
        falha = RuntimeError("a emissão terminou sem erro e sem documento gravado")
    return _da_falha(falha, vez, settings)


async def _tem_documento(db: AsyncSession, vez: Vez) -> bool:
    """A referência tem documento **com este conteúdo**? Com outro, quem o emitiu foi outra requisição."""
    gravado = await db.scalar(
        select(DocumentoV2.hash_pedido).where(
            DocumentoV2.tenant_id == vez.tenant_id,
            DocumentoV2.modelo == vez.contexto.modelo,
            DocumentoV2.referencia == vez.referencia,
        )
    )
    return bool(gravado == vez.hash_pedido)


async def processar(
    fabrica: async_sessionmaker[AsyncSession],
    vez: Vez,
    settings: Settings,
    cota: EmissaoCota,
    transporte: FabricaDeTransporte,
) -> str:
    """Emite a linha e grava o desfecho. Devolve a situação em que ela ficou."""
    with contexto_consumidor.usando(vez.consumidor_id, vez.tenant_id):
        try:
            async with fabrica() as db:
                desfecho = await _tentar(db, vez, settings, cota, transporte)
        except asyncio.CancelledError:
            # Desligamento ou teto do job: solta a trava já, sem gastar tentativa. A repetição acha o que foi gravado.
            await asyncio.shield(_soltar_em(fabrica, vez, Desfecho(None, conta_tentativa=False)))
            raise
        if not await _soltar_em(fabrica, vez, desfecho):
            return "trava_perdida"
        return desfecho.situacao or "na_fila"


async def _soltar_em(
    fabrica: async_sessionmaker[AsyncSession], vez: Vez, desfecho: Desfecho
) -> bool:
    async with fabrica() as db:
        return await _soltar(db, vez, desfecho)


async def processar_fila(
    fabrica: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    cota: EmissaoCota = COTA_PADRAO,
    transporte: FabricaDeTransporte = TransporteAbrasfDoTenant,
    orcamento_s: float = ORCAMENTO_S,
) -> int:
    """Emite linhas até a fila esvaziar ou o orçamento de tempo acabar. Devolve quantas foram atendidas."""
    global _em_curso
    if _em_curso >= MAX_SIMULTANEOS:
        return 0
    _em_curso += 1
    try:
        fim = time.monotonic() + orcamento_s
        atendidas = 0
        while time.monotonic() < fim:
            async with fabrica() as db:
                vez = await pegar_proxima(db, settings)
            if vez is None:
                break
            await processar(fabrica, vez, settings, cota, transporte)
            atendidas += 1
        return atendidas
    finally:
        _em_curso -= 1


# ------------------------------------------------------------------------------------------- guarda


async def apagar_vencidas(db: AsyncSession) -> int:
    """Prévia não confirmada no prazo vira `expirada`; dela e da concluída com o prazo vencido saem as células. Faz commit.

    Ficam a situação, o motivo e a referência de cada linha. O documento fiscal não é tocado.
    """
    vencidas = list(
        await db.scalars(
            select(Importacao)
            .where(
                Importacao.estado.in_(("previa", "concluida")), Importacao.expira_em <= func.now()
            )
            .where(
                select(ImportacaoLinha.id)
                .where(
                    ImportacaoLinha.importacao_id == Importacao.id,
                    ImportacaoLinha.celulas.is_not(None),
                )
                .exists()
            )
            .with_for_update(skip_locked=True)
        )
    )
    for importacao in vencidas:
        if importacao.estado == "previa":
            importacao.estado = "expirada"
        await db.execute(
            update(ImportacaoLinha)
            .where(ImportacaoLinha.importacao_id == importacao.id)
            .values(celulas=None)
        )
        with contexto_consumidor.usando(importacao.consumidor_id, importacao.tenant_id):
            await auditoria.registrar(
                db,
                acao="importacao.apagar_conteudo",
                recurso_tipo="importacao",
                recurso_id=str(importacao.id),
                tenant_id=importacao.tenant_id,
                ator="worker",
                resultado=importacao.estado,
            )
    await db.commit()
    return len(vencidas)


__all__ = [
    "FALHA_INTERNA",
    "ORCAMENTO_S",
    "Desfecho",
    "Vez",
    "apagar_vencidas",
    "pegar_proxima",
    "processar",
    "processar_fila",
]
