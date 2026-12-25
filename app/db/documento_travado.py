"""Releitura com trava do documento fiscal, para gravar o que a autoridade respondeu.

Entre ler o documento e receber a resposta da rede, outra transação pode autorizá-lo, cancelá-lo ou apagá-lo. Quem
grava o desfecho relê a linha por aqui **depois** da resposta (nunca antes: a trava não atravessa a chamada de
rede) e decide sobre o que está gravado agora.
"""

from __future__ import annotations

import uuid
from typing import Any, cast

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.contingencia import DocumentoContingencia
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice


async def reler_linha_com_trava[Linha](
    sessao: AsyncSession,
    modelo: type[Linha],
    tenant_id: uuid.UUID,
    *condicoes: ColumnElement[bool],
) -> Linha | None:
    """Linha do tenant travada até o fim da transação; `None` se não existe (mais).

    `populate_existing` troca os valores antigos do objeto que já está na sessão. Alteração pendente nele se
    perde: faça `flush` antes de reler a mesma linha na mesma transação.
    """
    consulta: Any = (
        select(modelo)
        .where(cast(Any, modelo).tenant_id == tenant_id, *condicoes)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    linha: Linha | None = await sessao.scalar(consulta)
    return linha


async def reler_com_trava(
    sessao: AsyncSession, tenant_id: uuid.UUID, *condicoes: ColumnElement[bool]
) -> FiscalDocument | None:
    """Documento fiscal do tenant travado até o fim da transação; `None` se não existe (mais).

    A linha da contingência do documento, se houver, é travada antes dele: é a ordem única das travas de linha
    (`app.api.v2.documentos.travar_cadeia`), e quem grava a prova (`app.nfe.reconciliacao.registrar_autorizacao`) leva a
    linha junto sem inverter a ordem de quem já a travou (regularização, envio da substituta pela SVC). Só a trava: o
    objeto da linha na sessão não é relido."""
    documentos = select(FiscalDocument.id).where(FiscalDocument.tenant_id == tenant_id, *condicoes)
    # Um documento tem no máximo uma linha (única por tenant e documento).
    await sessao.scalar(
        select(DocumentoContingencia.id)
        .where(
            DocumentoContingencia.tenant_id == tenant_id,
            DocumentoContingencia.fiscal_document_id.in_(documentos.scalar_subquery()),
        )
        .with_for_update()
    )
    return await reler_linha_com_trava(sessao, FiscalDocument, tenant_id, *condicoes)


async def fechar_fatura(
    sessao: AsyncSession, documento: FiscalDocument, status: StatusFatura
) -> None:
    """Fatura do documento relida com trava e fechada em `status`; documento sem fatura (v2, transporte) não tem o
    que fechar.

    Ordem das travas: documento, registro v2, fatura (e, na contingência, a linha dela antes do documento). Quem
    chama já travou ou gravou os anteriores.

    Cancelada só fecha quando nenhum documento da fatura continua autorizado: a fatura que outro documento ainda
    acoberta (substituída e substituta, off-line e normal) fica como está. Quem chama já marcou o seu documento
    como cancelado. É a regra única para qualquer cancelamento.
    """
    if documento.invoice_id is None:
        return
    # A sessão não faz autoflush, e a releitura da fatura relê também os documentos dela (`selectin`): sem gravar
    # antes, a mudança pendente no documento se perderia.
    await sessao.flush()
    fatura = await sessao.scalar(
        select(Invoice)
        .where(Invoice.tenant_id == documento.tenant_id, Invoice.id == documento.invoice_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    # Inalcançável sem fatura: `fiscal_documents.invoice_id` tem FK com CASCADE para `invoices`.
    assert fatura is not None
    if status is StatusFatura.CANCELADA:
        # Importado aqui: `app.nfe.reconciliacao` usa `reler_com_trava` deste módulo.
        from app.nfe.reconciliacao import autorizacao_vigente

        if any(autorizacao_vigente(outro) for outro in fatura.documentos):
            return
    fatura.status = status


__all__ = ["fechar_fatura", "reler_com_trava", "reler_linha_com_trava"]
