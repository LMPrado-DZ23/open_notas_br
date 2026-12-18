"""Escolha do adapter NFS-e: dublê quando configurado, real quando não.

Existe para não repetir a decisão em três módulos (lote, integrações, worker) — repetição que já
produziu um defeito real: cada cópia montava `SefinNacionalClient(settings)` e passava `Settings`
no parâmetro `ambiente`, que espera `AmbienteFiscal`. Como `sefin_url()` decidia por
`ambiente is AmbienteFiscal.PRODUCAO`, qualquer outra coisa caía em **homologação**, sem erro (hoje é
`ValueError`).

O cliente real precisa de duas coisas que só o serviço de emissão conhece: o `AmbienteFiscal` do
tenant (`TenantFiscalConfig.ambiente`) e o certificado A1 dele. Por isso esta fábrica devolve
`None` no caminho real — `None` significa "o serviço monta o cliente", com os dados do tenant.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models.invoice import Invoice, InvoiceEvent
from app.nfse.adapter import SefinAdapter, SefinMockAdapter


def montar_adapter(settings: Settings) -> SefinAdapter | None:
    """Dublê apenas quando `NFSE_ADAPTER=mock`; caso contrário, `None`.

    Nunca devolve cliente real: quem monta o cliente real é
    `app.nfse.servico.emitir`, que tem ambiente do tenant e certificado em mãos.
    """
    if settings.nfse_adapter == "mock":
        return SefinMockAdapter()
    return None


async def duble_da_nota(sessao: AsyncSession, invoice: Invoice) -> SefinMockAdapter:
    """O dublê com os eventos já registrados nesta nota.

    Cada requisição cria o seu, e quem numera o evento é a SEFIN: sem memória, o segundo evento do mesmo tipo sairia
    com `nSeqEvento` 1, o do primeiro, e não provaria o pedido.
    """
    duble = SefinMockAdapter(invoice.ambiente)
    linhas = await sessao.scalars(
        select(InvoiceEvent).where(
            InvoiceEvent.invoice_id == invoice.id,
            InvoiceEvent.tipo.like("evento_%"),
            InvoiceEvent.status == "registrado",
        )
    )
    for linha in linhas:
        requisicao = linha.requisicao or {}
        chave = (str(requisicao.get("chave")), str(requisicao.get("codigo")), linha.sequencia)
        duble._eventos[chave] = (linha.xml_evento or "").encode()
    return duble
