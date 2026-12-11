"""Avisos de webhook do contrato v2 que não nascem de um documento (ONB-060, ONB-072).

- `certificado.vencendo` — o certificado A1 ativo entrou num limiar de vencimento (30, 15, 7 ou 1 dia; ONB-072).
  Um aviso por limiar: a chave do fato (`chave_evento`, `uq_webhook_deliveries_tenant_chave_evento`) impede
  repetir o mesmo limiar quando a tarefa roda de novo; só o limiar mais urgente alcançado é avisado, então um
  certificado que já está a 10 dias recebe o de 15 e nunca, depois, o de 30. `sequencia_aviso` é a posição do
  limiar (30 → 1, 15 → 2, 7 → 3, 1 → 4): cresce a cada aviso do mesmo certificado.
- `servico.degradado` — o circuito do autorizador de uma UF abriu ou fechou durante uma chamada do tenant.

Corpo mínimo e sem dado sensível, como o de documento: quem recebe consulta a API para saber o resto. A entrega,
a assinatura (`X-Notasbr-Signature`) e o reenvio são os mesmos de qualquer webhook (`app/webhooks/service.py`).
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.tenant import Tenant, TenantCertificate
from app.webhooks import service as webhooks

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
    sessao: AsyncSession, tenant: Tenant, *, chave_circuito: str, antes: str, depois: str
) -> None:
    """`servico.degradado` quando o circuito passa a aberto ou volta a fechado. Sem mudança, nada."""
    abriu = depois == "aberto" and antes != "aberto"
    fechou = depois == "fechado" and antes != "fechado"
    if not (abriu or fechou):
        return
    await webhooks.enfileirar(
        sessao,
        tenant,
        tipo_evento="servico.degradado",
        payload={
            "servico": chave_circuito,
            "estado": "degradado" if depois == "aberto" else "normalizado",
            "ocorrido_em": datetime.now(UTC).isoformat(timespec="seconds"),
        },
    )


__all__ = ["LIMIARES_DIAS", "avisar_certificados_vencendo", "avisar_circuito", "limiar_alcancado"]
