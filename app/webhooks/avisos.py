"""Avisos de webhook do contrato v2 que não nascem de um documento (ONB-060, ONB-072).

- `certificado.vencendo` — o certificado A1 ativo entrou num limiar de vencimento (30, 15, 7 ou 1 dia; ONB-072).
  Um aviso por limiar: a chave do fato (`chave_evento`, `uq_webhook_deliveries_tenant_chave_evento`) impede
  repetir o mesmo limiar quando a tarefa roda de novo; só o limiar mais urgente alcançado é avisado, então um
  certificado que já está a 10 dias recebe o de 15 e nunca, depois, o de 30. `sequencia_aviso` é a posição do
  limiar (30 → 1, 15 → 2, 7 → 3, 1 → 4): cresce a cada aviso do mesmo certificado.
- `servico.degradado` — o circuito de um autorizador abriu ou fechou durante uma chamada do tenant, em qualquer motor
  (todos passam por `app.core.resiliencia.executar`). Não repete o estado do último aviso do tenant para o circuito
  dentro de `JANELA_CIRCUITO`; quem ficou com um aviso desmentido (outro tenant fechou o circuito) também é avisado.
  O corpo leva o estado do circuito na hora da gravação e `sequencia_aviso`, que ordena os avisos.
- `recebido.novo` — a distribuição DF-e trouxe um documento que o tenant ainda não tinha (V7 E12, "webhook de
  documento recebido"): **um** aviso por linha nova na visão por chave (`documentos_recebidos`, escopo tenant +
  modelo + interessado + ambiente + chave). Atualização da mesma linha (resumo → completo, cancelamento), NSU
  repetido e reprocessamento do lote não avisam; a chave do fato (`chave_evento`) leva o escopo inteiro, então
  nem um segundo enfileiramento do mesmo documento vira outra entrega. O corpo tem só chave, modelo, direção,
  ambiente, interessado e tipo de conteúdo (resumo ou completo): nada do XML nem do emitente.

- `recebido.nsu_pulado` — a distribuição retomou pelo `ultNSU` de um 656 e deixou um intervalo de NSU sem buscar
  (`app/recebidos/intervalos.py`), ou a fila alcançou um NSU inicial negado (`motivo` diz qual dos dois).

- `recebido.nsu_corrigido` — o AN respondeu 656 com um `ultNSU` atrás do NSU inicial declarado, sem documento recebido
  desde a declaração: a distribuição passou a usar o do AN.

- `recebido.nsu_negado` — o AN negou o NSU inicial declarado (589, ou `maxNSU` atrás dele); um por negativa.

Corpo mínimo e sem dado sensível, como o de documento: quem recebe consulta a API para saber o resto. A entrega,
a assinatura (`X-Notasbr-Signature`) e o reenvio são os mesmos de qualquer webhook (`app/webhooks/service.py`).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, Integer, cast, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.consumidores import contexto
from app.core.ambiente import ambiente_fiscal
from app.core.idempotencia import travar
from app.core.resiliencia import registro_padrao
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.session import obter_sessionmaker_avisos
from app.nfe.identidade import mascarar
from app.webhooks import service as webhooks

logger = logging.getLogger(__name__)

#: Janela em que o mesmo circuito no mesmo estado não é avisado de novo (o circuito aberto é reprovado a cada 30 s).
JANELA_CIRCUITO = timedelta(minutes=15)
#: Até quando quem ouviu `normalizado` ainda é avisado de que o circuito voltou a cair.
MEMORIA_DA_VOLTA = timedelta(hours=24)
#: Teto da gravação de um aviso de serviço; passou, o aviso se perde (métrica e log).
TETO_DO_AVISO_S = 2.0
_SEQUENCIA = cast(WebhookDelivery.payload["sequencia_aviso"].astext, Integer)

#: Limiares em dias, do menos ao mais urgente (ONB-072).
LIMIARES_DIAS = (30, 15, 7, 1)


def limiar_alcancado(dias_restantes: float) -> int | None:
    """O limiar mais urgente já alcançado, ou `None` se ainda falta mais que 30 dias."""
    alcancados = [limiar for limiar in LIMIARES_DIAS if dias_restantes <= limiar]
    return min(alcancados) if alcancados else None


async def avisar_certificados_vencendo(
    sessao: AsyncSession, *, agora: datetime | None = None
) -> int:
    """Enfileira um `certificado.vencendo` por certificado ativo que alcançou um limiar. Devolve quantos."""
    momento = agora or datetime.now(UTC)
    linhas = (
        await sessao.execute(
            select(TenantCertificate, Tenant)
            .join(Tenant, Tenant.id == TenantCertificate.tenant_id)
            .where(TenantCertificate.ativo.is_(True), TenantCertificate.valido_ate.is_not(None))
        )
    ).all()
    enfileirados = 0
    for certificado, tenant in linhas:
        assert certificado.valido_ate is not None  # filtrado na consulta
        dias = (certificado.valido_ate - momento).total_seconds() / 86400
        limiar = limiar_alcancado(dias)
        if limiar is None:
            continue
        entrega = await webhooks.enfileirar(
            sessao,
            tenant,
            tipo_evento="certificado.vencendo",
            payload={
                "chave": f"{certificado.id}:{limiar}",
                "certificado_id": str(certificado.id),
                "limiar_dias": limiar,
                "vence_em": certificado.valido_ate.date().isoformat(),
                "sequencia_aviso": LIMIARES_DIAS.index(limiar) + 1,
                "ocorrido_em": momento.isoformat(timespec="seconds"),
            },
        )
        enfileirados += entrega is not None
    return enfileirados


async def _ultimo_do_circuito(
    sessao: AsyncSession, tenant_id: uuid.UUID, chave_circuito: str
) -> WebhookDelivery | None:
    return await sessao.scalar(
        select(WebhookDelivery)
        .where(*_do_circuito(chave_circuito), WebhookDelivery.tenant_id == tenant_id)
        .order_by(_SEQUENCIA.desc())
        .limit(1)
    )


def _do_circuito(chave_circuito: str) -> tuple[ColumnElement[bool], ...]:
    return (
        WebhookDelivery.consumidor_id.is_(None),
        WebhookDelivery.tipo_evento == "servico.degradado",
        WebhookDelivery.payload["servico"].astext == chave_circuito,
    )


def _ha_menos_de(aviso: WebhookDelivery, prazo: timedelta, momento: datetime) -> bool:
    return momento - datetime.fromisoformat(aviso.payload["ocorrido_em"]) < prazo


async def avisar_circuito(
    sessao: AsyncSession,
    tenant: Tenant,
    *,
    chave_circuito: str,
    estado: str,
    agora: datetime | None = None,
) -> None:
    """`servico.degradado` com o `estado` do circuito, salvo se o último aviso do tenant já diz isso há pouco.

    `sequencia_aviso` ordena os avisos do tenant para o circuito: vale o de maior número.
    """
    momento = agora or datetime.now(UTC)
    ultimo = await _ultimo_do_circuito(sessao, tenant.id, chave_circuito)
    if (
        ultimo is not None
        and ultimo.payload["estado"] == estado
        and _ha_menos_de(ultimo, JANELA_CIRCUITO, momento)
    ):
        return
    sequencia = 1 if ultimo is None else ultimo.payload["sequencia_aviso"] + 1
    await webhooks.enfileirar(
        sessao,
        tenant,
        tipo_evento="servico.degradado",
        payload={
            "servico": chave_circuito,
            "estado": estado,
            "sequencia_aviso": sequencia,
            "ocorrido_em": momento.isoformat(timespec="seconds"),
        },
        chave_evento=f"servico:{chave_circuito}:{sequencia}",
    )


def _estado_atual(chave_circuito: str) -> str:
    fechado = str(registro_padrao.obter(chave_circuito).estado) == "fechado"
    return "normalizado" if fechado else "degradado"


async def _com_aviso_desatualizado(sessao: AsyncSession, chave_circuito: str) -> list[uuid.UUID]:
    """Quem ficou com um aviso que o estado atual desmente: outro tenant fechou (ou reabriu) o circuito.

    Quem tem `degradado` por último sempre sabe da volta; a nova queda só vai a quem ouviu `normalizado` há pouco.
    """
    momento = datetime.now(UTC)
    ultimos = await sessao.scalars(
        select(WebhookDelivery)
        .where(*_do_circuito(chave_circuito))
        .ext(distinct_on(WebhookDelivery.tenant_id))
        .order_by(WebhookDelivery.tenant_id, _SEQUENCIA.desc())
    )
    estado = _estado_atual(chave_circuito)
    return [
        aviso.tenant_id
        for aviso in ultimos
        if aviso.payload["estado"] != estado
        and (
            aviso.payload["estado"] == "degradado" or _ha_menos_de(aviso, MEMORIA_DA_VOLTA, momento)
        )
    ]


async def _gravar_aviso(chamador: uuid.UUID, chave_circuito: str) -> None:
    async with obter_sessionmaker_avisos()() as sessao:
        destinatarios = [chamador]
        # O circuito do simulador é de teste: o que um tenant simula não é notícia para outro.
        if not chave_circuito.startswith("simulador:"):
            destinatarios += await _com_aviso_desatualizado(sessao, chave_circuito)
        for tenant_id in dict.fromkeys(destinatarios):
            await travar(sessao, tenant_id, f"aviso:{chave_circuito}")
            tenant = await sessao.get(Tenant, tenant_id)
            if tenant is None:
                continue
            # O estado é lido com a trava: o último aviso gravado diz o que o circuito é agora.
            await avisar_circuito(
                sessao,
                tenant,
                chave_circuito=chave_circuito,
                estado=_estado_atual(chave_circuito),
            )
            await sessao.commit()


#: Gravações em curso e, delas, as que ainda não começaram (uma por tenant e circuito).
_em_curso: set[asyncio.Task[None]] = set()
_a_comecar: dict[tuple[uuid.UUID, str], asyncio.Task[None]] = {}
_perdidos = 0


def perdidos() -> int:
    """Avisos de serviço que este processo não conseguiu gravar (teto ou erro)."""
    return _perdidos


async def _entregar(chamador: uuid.UUID, chave_circuito: str) -> None:
    global _perdidos
    # A partir daqui uma nova mudança agenda outra gravação.
    _a_comecar.pop((chamador, chave_circuito), None)
    try:
        async with asyncio.timeout(TETO_DO_AVISO_S):
            await _gravar_aviso(chamador, chave_circuito)
    except Exception as exc:
        _perdidos += 1
        logger.warning(
            "servico_degradado_nao_avisado",
            extra={"circuito": chave_circuito, "erro": type(exc).__name__},
        )


async def ao_mudar_de_circuito(chave_circuito: str, antes: str, depois: str) -> None:
    """Agenda o aviso ao tenant da chamada em curso (`app.consumidores.contexto`); sem tenant, ninguém é avisado.

    Não espera o banco: a chamada ao autorizador pode estar com a prova da nota ainda sem commit. A gravação tem
    pool, transação e teto próprios, e a falha dela nunca chega à emissão.
    """
    tenant_id = contexto.tenant_atual()
    if tenant_id is None:
        return
    alvo = (tenant_id, chave_circuito)
    pendente = _a_comecar.get(alvo)
    if pendente is not None and not pendente.done():
        return
    tarefa = asyncio.create_task(_entregar(tenant_id, chave_circuito))
    _a_comecar[alvo] = tarefa
    _em_curso.add(tarefa)
    tarefa.add_done_callback(_em_curso.discard)


async def esperar_avisos() -> None:
    """Espera as gravações agendadas neste laço (encerramento do processo e testes)."""
    while _em_curso:
        await asyncio.gather(*list(_em_curso), return_exceptions=True)


registro_padrao.observador = ao_mudar_de_circuito


async def avisar_nsu_pulado(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    controle_id: uuid.UUID,
    modelo: str,
    interessado: str,
    ambiente: str,
    de: str,
    ate: str,
    orientacao: str,
    motivo: str | None = None,
) -> None:
    """`recebido.nsu_pulado`: o intervalo de `de` a `ate` não veio pela distribuição (656 adiante, ou NSU negado)."""
    tenant = await sessao.get(Tenant, tenant_id)
    assert tenant is not None, "o controle pertence a um tenant que existe (FK)"
    nome = ambiente_fiscal(ambiente).value
    await webhooks.enfileirar(
        sessao,
        tenant,
        tipo_evento="recebido.nsu_pulado",
        payload={
            "modelo": modelo,
            "ambiente": nome,
            "interessado": mascarar(interessado),
            "de": de,
            "ate": ate,
            "orientacao": orientacao,
            "motivo": motivo,
            "ocorrido_em": datetime.now(UTC).isoformat(timespec="seconds"),
        },
        # O identificador do controle no lugar do documento: o CPF não entra na chave do fato.
        chave_evento=f"recebido:{modelo}-{nome}-{controle_id}-{de}-{ate}:recebido.nsu_pulado",
    )


async def avisar_nsu_corrigido(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    controle_id: uuid.UUID,
    modelo: str,
    interessado: str,
    ambiente: str,
    de: str,
    para: str,
) -> None:
    """`recebido.nsu_corrigido`: o AN desmentiu o NSU inicial declarado, e a distribuição passou a usar o dele."""
    tenant = await sessao.get(Tenant, tenant_id)
    assert tenant is not None, "o controle pertence a um tenant que existe (FK)"
    nome = ambiente_fiscal(ambiente).value
    await webhooks.enfileirar(
        sessao,
        tenant,
        tipo_evento="recebido.nsu_corrigido",
        payload={
            "modelo": modelo,
            "ambiente": nome,
            "interessado": mascarar(interessado),
            "de": de,
            "para": para,
            "ocorrido_em": datetime.now(UTC).isoformat(timespec="seconds"),
        },
        # Com o instante: o dono pode declarar o mesmo número errado de novo, e é outro fato.
        chave_evento=f"recebido:{modelo}-{nome}-{controle_id}-{de}-{para}-{datetime.now(UTC).isoformat()}",
    )


async def avisar_nsu_negado(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    controle_id: uuid.UUID,
    modelo: str,
    interessado: str,
    ambiente: str,
    declarado: str,
    cstat: str,
) -> None:
    """`recebido.nsu_negado`: o AN negou o NSU inicial declarado; o dono ainda pode declarar outro."""
    tenant = await sessao.get(Tenant, tenant_id)
    assert tenant is not None, "o controle pertence a um tenant que existe (FK)"
    nome = ambiente_fiscal(ambiente).value
    momento = datetime.now(UTC)
    await webhooks.enfileirar(
        sessao,
        tenant,
        tipo_evento="recebido.nsu_negado",
        payload={
            "modelo": modelo,
            "ambiente": nome,
            "interessado": mascarar(interessado),
            "nsu_declarado": declarado,
            "cstat": cstat,
            "ocorrido_em": momento.isoformat(timespec="seconds"),
        },
        chave_evento=f"recebido:{modelo}-{nome}-{controle_id}-{declarado}-{momento.isoformat()}:recebido.nsu_negado",
    )


def _escopo_do_aviso(linha: DocumentoRecebido) -> str:
    """Parte da chave de idempotência do aviso: o CNPJ como antes; o CPF não entra (a chave fica em banco e pode
    aparecer em log de entrega), o id da linha é único por (tipo, documento, modelo, ambiente, chave)."""
    return f"cpf-{linha.id}" if linha.tipo_interessado == "CPF" else linha.cnpj


async def avisar_recebidos_novos(
    sessao: AsyncSession, tenant_id: uuid.UUID, linhas: Sequence[DocumentoRecebido]
) -> int:
    """`recebido.novo` para cada linha nova da visão por chave. Devolve quantos foram enfileirados."""
    if not linhas:
        return 0
    tenant = await sessao.get(Tenant, tenant_id)
    assert tenant is not None, "a linha recebida pertence a um tenant que existe (FK)"
    momento = datetime.now(UTC).isoformat(timespec="seconds")
    enfileirados = 0
    for linha in linhas:
        ambiente = ambiente_fiscal(linha.ambiente).value
        entrega = await webhooks.enfileirar(
            sessao,
            tenant,
            tipo_evento="recebido.novo",
            payload={
                "chave": linha.chave,
                "modelo": linha.modelo,
                "direcao": linha.direcao,
                "ambiente": ambiente,
                # CPF do destinatário pessoa física vai mascarado; o CNPJ, como veio.
                "interessado": mascarar(linha.cnpj),
                "tipo": linha.tipo,
                "ocorrido_em": momento,
            },
            chave_evento=(
                f"recebido:{linha.modelo}-{ambiente}-{_escopo_do_aviso(linha)}-{linha.chave}:recebido.novo:novo"
            ),
        )
        enfileirados += entrega is not None
    return enfileirados


__all__ = [
    "JANELA_CIRCUITO",
    "LIMIARES_DIAS",
    "MEMORIA_DA_VOLTA",
    "TETO_DO_AVISO_S",
    "ao_mudar_de_circuito",
    "avisar_certificados_vencendo",
    "avisar_circuito",
    "avisar_nsu_corrigido",
    "avisar_nsu_negado",
    "avisar_nsu_pulado",
    "avisar_recebidos_novos",
    "esperar_avisos",
    "limiar_alcancado",
    "perdidos",
]
