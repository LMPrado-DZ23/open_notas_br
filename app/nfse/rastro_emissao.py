"""Rastro que toda emissão de NFS-e deixa, igual para a emissão unitária, o lote e a substituição.

- **Laudo do cálculo** (`calculo_audit`), na MESMA transação da fatura: commitado à parte, uma emissão que
  falhasse depois deixaria laudo de um cálculo que nunca virou nota.
- **Métrica de emissão** por nota e desfecho (`autorizada`, `local`, `ambigua` ou o tipo do erro fiscal).
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.fiscal import hoje_em_brasilia
from app.core.metrics import registro
from app.db.models.invoice import Invoice
from app.db.models.tenant import Tenant
from app.nfse.injecao import UF_NACIONAL
from app.tax import auditoria_service, integracao_emissao


async def registrar_laudo(
    sessao: AsyncSession, tenant: Tenant, invoice: Invoice, *, municipio_ibge: str | None
) -> None:
    """Grava o laudo da emissão da fatura (valor, tomador e município; `uf` não vem no pedido)."""
    laudo = integracao_emissao.da_emissao(
        emitente={"uf": None},
        tomador=({"documento": invoice.tomador_documento} if invoice.tomador_documento else None),
        servico={
            "valor": invoice.valor_servico,
            "municipio_ibge": municipio_ibge,
            "codigo_tributacao_nacional": None,
        },
        resultado={},
        data_emissao=hoje_em_brasilia(),
        trace_id=invoice.id,
    )
    await auditoria_service.registrar(
        sessao, tenant_id=tenant.id, laudo=laudo, invoice_id=invoice.id
    )


def contar_emissao(resultado: str) -> None:
    """Uma nota no desfecho `resultado`, como a emissão unitária conta."""
    registro.registrar_emissao(autorizador=UF_NACIONAL, resultado=resultado)
