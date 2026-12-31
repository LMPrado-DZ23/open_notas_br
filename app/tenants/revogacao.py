"""O registro da revogação na trilha, em transação própria e depois do corte.

A trilha põe em fila tudo o que a empresa grava, inclusive o que a chave vazada está gravando. O corte não entra nessa fila: ele
confirma sozinho e deixa anotado na linha da empresa o que falta registrar, com o autor. O registro vem em seguida e apaga a
anotação na mesma transação, então cada revogação entra na trilha uma vez, mesmo que o processo caia entre as duas ou a
chamada se repita. Quem emite ou cria chave registra antes o que estiver anotado, para a trilha contar na ordem em que aconteceu.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.consumidores import contexto
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.empresa_travada import Reconferir, travar_empresa
from app.db.models.tenant import Tenant
from app.db.trilha import transacao_da_trilha

logger = logging.getLogger(__name__)


def anotar(
    tenant: Tenant,
    *,
    acao: str,
    recurso_tipo: str,
    recurso_id: uuid.UUID,
    ator: str,
    resultado: str,
    detalhe: dict[str, str],
) -> None:
    """Para quem revoga com a empresa travada (`travar_empresa`)."""
    evento = {
        "acao": acao,
        "recurso_tipo": recurso_tipo,
        "recurso_id": str(recurso_id),
        "ator": ator,
        "resultado": resultado,
        "detalhe": {**detalhe, "revogada_em": datetime.now(UTC).isoformat()},
    }
    # Lista nova: o SQLAlchemy não vê a mutação de um JSONB.
    tenant.revogacoes_a_registrar = [*(tenant.revogacoes_a_registrar or ()), evento]


async def registrar_anotadas(sessao: AsyncSession, tenant: Tenant) -> None:
    """Grava as anotadas e limpa a anotação. Com a empresa travada: sem isso, duas chamadas gravariam a mesma."""
    # Quem registra pode não ser quem revogou: o consumidor desta requisição não é o autor.
    with contexto.usando(None, tenant.id):
        for evento in tenant.revogacoes_a_registrar or ():
            await auditoria.registrar(sessao, tenant_id=tenant.id, **evento)
    tenant.revogacoes_a_registrar = None


async def travar_para_chave_nova(
    sessao: AsyncSession, tenant_id: uuid.UUID, reconferir: Reconferir | None
) -> Tenant:
    """A empresa travada para o dono criar ou trocar chave, com as revogações anotadas já na trilha.

    O pedido que esperava pela trava enquanto a plataforma cortava o acesso cai com ele: `REVOGACAO_SIMULTANEA`. A chave que ele
    deixaria sobreviveria ao corte sem ninguém ter decidido isso depois dele. `reconferir` é a credencial de quem pede; a plataforma não tem o que reconferir.
    """
    visto = (await sessao.get_one(Tenant, tenant_id)).acesso_revogado_em
    tenant = await travar_empresa(sessao, tenant_id)
    if tenant.acesso_revogado_em != visto:
        raise ErroDeCliente(CodigoErro.REVOGACAO_SIMULTANEA)
    if reconferir is not None:
        await reconferir()
    await registrar_anotadas(sessao, tenant)
    return tenant


async def registrar_a_parte(tenant_id: uuid.UUID) -> bool:
    """Depois do corte confirmado. `False`: não deu para registrar agora, e a anotação continua lá para a próxima vez.

    Nenhuma falha daqui sobe: o acesso já está cortado, e um erro na resposta diria o contrário.
    """
    try:
        async with transacao_da_trilha() as sessao:
            await registrar_anotadas(sessao, await travar_empresa(sessao, tenant_id))
    except Exception as falha:
        logger.warning(
            "revogacao_por_registrar",
            extra={"tenant_id": str(tenant_id), "falha": type(falha).__name__},
        )
        return False
    return True


__all__ = ["anotar", "registrar_a_parte", "registrar_anotadas", "travar_para_chave_nova"]
