"""Avisos de webhook do contrato v2 que não nascem de um documento (ONB-060, ONB-072).

- `certificado.vencendo` — o certificado A1 ativo entrou num limiar de vencimento (30, 15, 7 ou 1 dia; ONB-072).
  Um aviso por limiar: a chave do fato (`chave_evento`, `uq_webhook_deliveries_tenant_chave_evento`) impede
  repetir o mesmo limiar quando a tarefa roda de novo; só o limiar mais urgente alcançado é avisado, então um
  certificado que já está a 10 dias recebe o de 15 e nunca, depois, o de 30. `sequencia_aviso` é a posição do
  limiar (30 → 1, 15 → 2, 7 → 3, 1 → 4): cresce a cada aviso do mesmo certificado.
- `servico.degradado` — o circuito de um autorizador abriu ou fechou durante uma chamada do tenant, em qualquer motor
  (todos passam por `app.core.resiliencia.executar`). Um aviso por circuito, estado e janela de `JANELA_CIRCUITO`.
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

import logging
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.consumidores import contexto
from app.core.ambiente import ambiente_fiscal
from app.core.resiliencia import registro_padrao
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.session import obter_sessionmaker
from app.nfe.identidade import mascarar
from app.webhooks import service as webhooks

logger = logging.getLogger(__name__)

#: Janela em que o mesmo circuito no mesmo estado não é avisado de novo (o circuito aberto é reprovado a cada 30 s).
JANELA_CIRCUITO = timedelta(minutes=15)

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


async def avisar_circuito(
    sessao: AsyncSession,
    tenant: Tenant,
    *,
    chave_circuito: str,
    antes: str,
    depois: str,
    agora: datetime | None = None,
) -> None:
    """`servico.degradado` quando o circuito passa a aberto ou volta a fechado. Sem mudança, nada."""
    abriu = depois == "aberto" and antes != "aberto"
    fechou = depois == "fechado" and antes != "fechado"
    if not (abriu or fechou):
        return
    momento = agora or datetime.now(UTC)
    estado = "degradado" if abriu else "normalizado"
    janela = int(momento.timestamp() // JANELA_CIRCUITO.total_seconds())
    await webhooks.enfileirar(
        sessao,
        tenant,
        tipo_evento="servico.degradado",
        payload={
            "servico": chave_circuito,
            "estado": estado,
            "ocorrido_em": momento.isoformat(timespec="seconds"),
        },
        chave_evento=f"servico:{chave_circuito}:{estado}:{janela}",
    )


async def ao_mudar_de_circuito(chave_circuito: str, antes: str, depois: str) -> None:
    """Avisa o tenant da chamada em curso (`app.consumidores.contexto`); sem tenant, ninguém é avisado.

    Transação própria: a da chamada pode ser desfeita, e a queda do autorizador aconteceu mesmo assim. Uma falha
    aqui não troca o resultado da chamada ao autorizador.
    """
    tenant_id = contexto.tenant_atual()
    if tenant_id is None:
        return
    try:
        async with obter_sessionmaker()() as sessao:
            tenant = await sessao.get(Tenant, tenant_id)
            if tenant is None:
                return
            await avisar_circuito(
                sessao, tenant, chave_circuito=chave_circuito, antes=antes, depois=depois
            )
            await sessao.commit()
    except Exception as exc:
        logger.warning(
            "servico_degradado_nao_avisado",
            extra={"circuito": chave_circuito, "erro": type(exc).__name__},
        )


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
    "ao_mudar_de_circuito",
    "avisar_certificados_vencendo",
    "avisar_circuito",
    "avisar_nsu_corrigido",
    "avisar_nsu_negado",
    "avisar_nsu_pulado",
    "avisar_recebidos_novos",
    "limiar_alcancado",
]
