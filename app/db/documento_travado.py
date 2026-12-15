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

from app.db.models.invoice import FiscalDocument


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
    """Documento fiscal do tenant travado até o fim da transação; `None` se não existe (mais)."""
    return await reler_linha_com_trava(sessao, FiscalDocument, tenant_id, *condicoes)


__all__ = ["reler_com_trava", "reler_linha_com_trava"]
