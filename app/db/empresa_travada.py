"""Trava da empresa (`tenants`): a primeira de toda operação que mexe em chave, vínculo ou trilha dela.

**A ordem é uma só: empresa, depois chaves e vínculos, depois a cabeça da trilha.** Quem grava linha que referencia a empresa
também a trava (a chave estrangeira), então a ordem vale para quem só insere: pegar outra linha antes deixa a revogação do acesso
e a operação uma à espera da outra, e o PostgreSQL desfaz uma das duas.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.tenant import Tenant


async def travar_empresa(sessao: AsyncSession, tenant_id: uuid.UUID) -> Tenant:
    """Para mudar chave ou vínculo: a empresa relida e só desta transação até o fim. Inexistente: `NoResultFound`."""
    return await sessao.get_one(Tenant, tenant_id, with_for_update=True, populate_existing=True)


async def segurar_empresa(sessao: AsyncSession, tenant_id: uuid.UUID) -> None:
    """Para só inserir linha que a referencia: a mesma trava da chave estrangeira, pega antes. Não põe inserções em fila."""
    await sessao.execute(
        select(Tenant.id).where(Tenant.id == tenant_id).with_for_update(read=True, key_share=True)
    )
