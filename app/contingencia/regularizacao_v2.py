"""Regularização, pelo worker, do que o `/v2` emitiu em contingência com transmissão posterior (ONB-043).

A NFC-e off-line já tem a fila dela (`regularizacao_nfce`), com as regras do varejo. Aqui vão os outros: EPEC e FS-DA da
NF-e e o off-line do CT-e, CT-e OS, CT-e Simplificado, MDF-e, DC-e, NFCom, NFAg e NFGás. No contrato v2 quem cuida da
contingência é este serviço; o documento do `/v1` continua com quem o emitiu.

O passo é o da rota (`app.api.v2.contingencia.dar_um_passo`): mesma chave, consulta antes de reenviar o que ficou sem
desfecho, trava de produção e de escopo, e nada travado durante a rede. Aqui ficam só a fila e a espera:

- a linha é escolhida com `FOR UPDATE SKIP LOCKED` e reservada (`proxima_tentativa`) num commit antes da rede; se o worker
  cair, ela volta quando a reserva vence;
- a espera cresce com a idade da contingência (1, 5, 15 e 60 min): o problema técnico ainda não terminou;
- vencido o prazo do manual, sai uma vez o aviso `contingencia.prazo_vencido`, e a transmissão continua (a autorização
  sai fora de prazo, 150);
- a nota encerrada porque o EPEC nunca foi registrado (`contingencia.encerrada_sem_epec`) só é consultada, uma vez por dia
  até o fim do prazo: o evento que aparecer com atraso a reabre;
- documento simulado, substituído por outra referência ou já rejeitado não entra na fila.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v2 import contingencia as contingencia_v2
from app.consumidores import contexto
from app.contingencia import desfecho, regras
from app.contingencia import servico as contingencia
from app.contingencia.regularizacao_nfce import (
    ESPERAS,
    MODELO,
    RESERVA,
    avisar_prazo,
    relogio_do_sistema,
    transporte_do_tenant,
)
from app.contrato_v2 import contingencia as contrato
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.documento_travado import reler_com_trava
from app.db.models.contingencia import (
    STATUS_AUTORIZADA,
    STATUS_PENDENTE,
    STATUS_SEM_CONFIRMACAO,
    DocumentoContingencia,
)
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.nfe.transporte import TransporteSOAP
from app.tenants.chaves import exigir_emissao_da_empresa

logger = logging.getLogger(__name__)

ATOR = "worker:regularizacao-v2"
#: Idade da contingência a partir da qual vale cada espera de `ESPERAS`.
IDADES = (timedelta(0), timedelta(minutes=10), timedelta(hours=1), timedelta(hours=6))
#: Recusas que não dependem do autorizador: só mudam com uma ação do operador.
BLOQUEIOS = frozenset(
    {
        CodigoErro.ESCOPO_INSUFICIENTE,
        CodigoErro.AMBIENTE_PRODUCAO_NAO_HABILITADO,
        CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
        CodigoErro.CERTIFICADO_AUSENTE,
        CodigoErro.CERTIFICADO_VENCIDO,
    }
)


def espera(idade: timedelta) -> timedelta:
    return next(
        passo
        for passo, desde in zip(reversed(ESPERAS), reversed(IDADES), strict=True)
        if idade >= desde or not desde
    )


async def _reservar(sessao: AsyncSession, agora: datetime) -> DocumentoContingencia | None:
    """A linha do `/v2` mais antiga livre e vencida, reservada até `agora + RESERVA` (sem commit)."""
    do_v2 = exists().where(
        DocumentoV2.tenant_id == DocumentoContingencia.tenant_id,
        DocumentoV2.fiscal_document_id == DocumentoContingencia.fiscal_document_id,
        DocumentoV2.ambiente != "simulacao",
    )
    linha: DocumentoContingencia | None = await sessao.scalar(
        select(DocumentoContingencia)
        .where(
            or_(and_(contingencia.na_fila(), ~contrato.substituida()), contingencia.vigiada()),
            DocumentoContingencia.autorizador == regras.AUTORIZADOR_NORMAL,
            DocumentoContingencia.modelo != MODELO,
            or_(
                DocumentoContingencia.proxima_tentativa.is_(None),
                DocumentoContingencia.proxima_tentativa <= agora,
            ),
            do_v2,
        )
        .order_by(
            DocumentoContingencia.proxima_tentativa.asc().nulls_first(),
            DocumentoContingencia.emitido_em.asc(),
            DocumentoContingencia.chave.asc(),
        )
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if linha is not None:
        contingencia.reservar_para_o_worker(linha, ate=agora + RESERVA)
    return linha


async def _devolver(
    sessao: AsyncSession, linha_id: uuid.UUID, agora: datetime, *, ate: timedelta | None
) -> str:
    """Relê a linha com trava e marca a próxima tentativa do que ainda está pendente. Devolve a situação dela."""
    linha = await sessao.scalar(
        select(DocumentoContingencia)
        .where(DocumentoContingencia.id == linha_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if linha is None:
        return "adiadas"  # o documento saiu durante a rodada, e a linha com ele
    if contingencia.encerrada_sem_epec(linha):
        # A consulta marcou a próxima vigia; sem resposta, a reserva desta rodada ainda está lá.
        sem_resposta = linha.proxima_tentativa == agora + RESERVA
        if sem_resposta:
            linha.proxima_tentativa = agora + (ate or ESPERAS[-1])
        await sessao.commit()
        return "adiadas" if sem_resposta else "rejeitadas"
    if linha.status not in (STATUS_PENDENTE, STATUS_SEM_CONFIRMACAO):
        linha.proxima_tentativa = None
        await sessao.commit()
        return "autorizadas" if linha.status == STATUS_AUTORIZADA else "rejeitadas"
    if not contingencia.envio_vigente(linha):
        linha.proxima_tentativa = agora + (ate or espera(agora - linha.emitido_em))
    await sessao.commit()
    return "adiadas"


async def processar_pendentes(
    sessao: AsyncSession,
    *,
    transporte_de: Callable[[AsyncSession, uuid.UUID], TransporteSOAP] = transporte_do_tenant,
    limite: int = 20,
    relogio: Callable[[], datetime] = relogio_do_sistema,
) -> dict[str, int]:
    """Até `limite` documentos, um por vez, cada um com commits próprios e o transporte do tenant dono. Devolve a
    contagem por desfecho."""
    contagem = dict.fromkeys(
        ("autorizadas", "rejeitadas", "adiadas", "bloqueadas", "falhas", "avisos"), 0
    )
    for _ in range(limite):
        agora = relogio()
        linha = await _reservar(sessao, agora)
        if linha is None:
            break
        linha_id, chave, tenant_id = linha.id, linha.chave, linha.tenant_id
        ate: timedelta | None = None
        falha: str | None = None
        try:
            tenant = await sessao.get(Tenant, tenant_id)
            assert tenant is not None  # chave estrangeira com CASCADE
            documento = await reler_com_trava(
                sessao, tenant_id, FiscalDocument.id == linha.fiscal_document_id
            )
            assert documento is not None  # a FK da linha é composta com a do documento
            # Uma consulta já trouxe a prova: a contingência terminou, não há prazo a avisar nem o que transmitir.
            if await desfecho.sincronizar(
                sessao, ator=ATOR, tenant_id=tenant_id, linha=linha, documento=documento
            ):
                contagem["autorizadas"] += 1
                continue
            if not contingencia.encerrada_sem_epec(linha):
                contagem["avisos"] += await avisar_prazo(sessao, tenant, linha, agora)
            await desfecho.normalizar(sessao, linha, documento)
            await sessao.commit()
            # A rota passa pelo escopo na dependência; aqui a chave do tenant pode ter sido trocada por uma de leitura.
            await exigir_emissao_da_empresa(sessao, tenant)
            with contexto.usando(contexto.atual(), tenant_id, tenant.consumidor_id):
                await contingencia_v2.dar_um_passo(
                    sessao, tenant, linha, transporte=transporte_de(sessao, tenant_id), ator=ATOR
                )
        except ErroDeCliente as exc:
            await sessao.rollback()
            logger.info(
                "regularizacao_v2_sem_desfecho", extra={"chave": chave, "codigo": exc.codigo.value}
            )
            if exc.codigo in BLOQUEIOS:
                ate, falha = ESPERAS[-1], "bloqueadas"
        except Exception:
            # Isolamento por item: a fila segue, e a linha sem desfecho é consultada antes de qualquer reenvio.
            logger.exception("regularizacao_v2_inesperada", extra={"chave": chave})
            await sessao.rollback()
            ate, falha = ESPERAS[-1], "falhas"
        situacao = await _devolver(sessao, linha_id, agora, ate=ate)
        contagem[falha or situacao] += 1
    return contagem


__all__ = ["ATOR", "espera", "processar_pendentes"]
