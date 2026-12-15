"""Releitura com trava do documento fiscal, para gravar o que a autoridade respondeu.

Entre ler o documento e receber a resposta da rede, outra transação pode autorizá-lo, cancelá-lo ou apagá-lo. Quem
grava o desfecho relê a linha por aqui **depois** da resposta (nunca antes: a trava não atravessa a chamada de
rede) e decide sobre o que está gravado agora.
"""

from __future__ import annotations

import uuid

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.invoice import FiscalDocument


async def reler_com_trava(
    sessao: AsyncSession, tenant_id: uuid.UUID, *condicoes: ColumnElement[bool]
) -> FiscalDocument | None:
    """Documento do tenant travado até o fim da transação; `None` se não existe (mais).

    `populate_existing` troca os valores antigos do objeto que já está na sessão. Alteração pendente nele se
    perde: faça `flush` antes de reler o mesmo documento na mesma transação.
    """
    documento: FiscalDocument | None = await sessao.scalar(
        select(FiscalDocument)
        .where(FiscalDocument.tenant_id == tenant_id, *condicoes)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return documento


__all__ = ["reler_com_trava"]
