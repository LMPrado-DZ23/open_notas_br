"""Trava da empresa (`tenants`): a primeira de toda operação que mexe em chave, vínculo ou trilha dela.

**A ordem é uma só: empresa; consumidor; a credencial de quem pede (`nbc_` ou chave de serviço); credenciais, chaves e vínculos, cada
tabela por id; lotes; e a cabeça da trilha por último.** Pula-se o que não se usa, nunca se volta. Quem muda a linha da empresa também a trava, e
por isso `encadear` manda ao banco o que falta gravar antes de pegar a cabeça. Na ordem inversa, uma operação fica à espera da
outra, e o PostgreSQL desfaz uma das duas.

**A trava nunca espera por quem só insere.** `FOR NO KEY UPDATE` põe em fila quem muda chave ou vínculo e convive com a trava da
chave estrangeira. Um `FOR UPDATE` esperaria por todos que a seguram, e quem chega depois passa à frente dele: com a chave
vazada gravando sem parar, a revogação não entraria. Pela mesma razão, `api_key_hash` e o hash do vínculo ficam em índice único
**parcial**: em índice comum, trocá-los pediria a trava que espera.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.tenant import Tenant

#: Confere de novo, já com a empresa travada, se quem pediu ainda pode; levanta a recusa.
Reconferir = Callable[[], Awaitable[None]]


async def travar_empresa(sessao: AsyncSession, tenant_id: uuid.UUID) -> Tenant:
    """A empresa relida e só desta transação até o fim. Inexistente: `NoResultFound`."""
    return await sessao.get_one(
        Tenant, tenant_id, with_for_update={"key_share": True}, populate_existing=True
    )
