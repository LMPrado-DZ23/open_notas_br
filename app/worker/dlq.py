"""DLQ: enfileirar, listar e reprocessar com isolamento de tenant e de consumidor.

O tenant é sempre exigido. O consumidor (ADR 0015, 2ª fatia) é gravado em todo item — o que originou o trabalho — e,
quando informado na leitura, também filtra: num tenant com vínculo, quem reprocessa em nome de um consumidor não
alcança o item do outro.

Na leitura o consumidor é **obrigatório** e explícito: ou o id do consumidor em nome de quem se age, ou
`QUALQUER_CONSUMIDOR`. Esquecer o filtro não compila na revisão — não há valor padrão que o desligue em silêncio.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.consumidores import contexto as contexto_consumidor
from app.db.models.dlq import ItemDLQ, StatusDLQ
from app.db.models.ops import WebhookDelivery

#: Valor de `consumidor_id` para quem **não** filtra por consumidor: a administração da plataforma, que atravessa
#: consumidores por natureza (`POST /v1/admin/dlq/{id}/replay` sem `consumidor_id`), e o próprio worker. Nenhuma rota
#: alcançável por chave de tenant, credencial de vínculo ou credencial de consumidor chama este módulo
#: (`tests/test_consumidores_filas.py::TestDLQ::test_so_rota_de_plataforma_chama_a_dlq`).
QUALQUER_CONSUMIDOR: Final[None] = None


class ErroDLQ(Exception):
    """Item inexistente, já processado, ou de outro tenant."""


async def enfileirar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    fila: str,
    payload: dict[str, Any],
    erro: str | None = None,
    trace_id: str | None = None,
    tentativas: int = 0,
    consumidor_id: uuid.UUID | None = None,
) -> ItemDLQ:
    """Guarda o trabalho que falhou. Não faz commit: quem chama controla a transação.

    `consumidor_id` omitido = o consumidor do contexto (requisição autenticada ou trabalho do worker).
    """
    item = ItemDLQ(
        tenant_id=tenant_id,
        consumidor_id=consumidor_id or contexto_consumidor.atual(),
        fila=fila,
        payload=payload,
        erro=(erro[:4000] if erro else None),
        trace_id=trace_id,
        tentativas=tentativas,
    )
    sessao.add(item)
    await sessao.flush()
    return item


async def listar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    status: StatusDLQ | None = StatusDLQ.PENDENTE,
    fila: str | None = None,
    limite: int = 50,
    consumidor_id: uuid.UUID | None,
) -> list[ItemDLQ]:
    filtros = [ItemDLQ.tenant_id == tenant_id]
    if consumidor_id is not None:
        filtros.append(ItemDLQ.consumidor_id == consumidor_id)
    if status is not None:
        filtros.append(ItemDLQ.status == status)
    if fila:
        filtros.append(ItemDLQ.fila == fila)
    consulta = select(ItemDLQ).where(*filtros).order_by(ItemDLQ.created_at).limit(limite)
    return list((await sessao.execute(consulta)).scalars().all())


async def por_id(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    consumidor_id: uuid.UUID | None,
) -> ItemDLQ | None:
    consulta = select(ItemDLQ).where(ItemDLQ.id == item_id, ItemDLQ.tenant_id == tenant_id)
    if consumidor_id is not None:
        consulta = consulta.where(ItemDLQ.consumidor_id == consumidor_id)
    return (await sessao.execute(consulta)).scalar_one_or_none()


async def travar_pendente(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    consumidor_id: uuid.UUID | None,
) -> ItemDLQ:
    """O item, travado até o fim da transação, se ele ainda está pendente: dois pedidos simultâneos não agem os dois.

    A entrega de webhook do item é travada antes dele, na ordem de quem a reabre ou entrega (`app.webhooks.service`).
    """
    item = await por_id(sessao, tenant_id=tenant_id, item_id=item_id, consumidor_id=consumidor_id)
    if item is None:
        raise ErroDLQ("item de DLQ não encontrado")
    falha = None
    if entrega_id := item.payload.get("entrega_id"):
        falha = await sessao.scalar(
            select(WebhookDelivery.ultimo_erro)
            .where(
                WebhookDelivery.id == uuid.UUID(entrega_id), WebhookDelivery.tenant_id == tenant_id
            )
            .with_for_update()
        )
    await sessao.refresh(item, with_for_update=True)
    if item.status is StatusDLQ.REPROCESSADO:
        # O aviso reenviado pode ter parado de novo (vínculo revogado, por exemplo): quem repete o pedido fica sabendo.
        depois = f". Última falha do aviso: {falha}" if falha else ""
        raise ErroDLQ(f"item já foi reprocessado; replay duplo reenviaria a nota{depois}")
    if item.status is StatusDLQ.DESCARTADO:
        raise ErroDLQ("item foi descartado e não pode ser reprocessado")
    return item


async def preparar_replay(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    consumidor_id: uuid.UUID | None,
) -> ItemDLQ:
    """Valida e marca o item para replay, devolvendo-o.

    **Não** executa a tarefa: quem reexecuta é o worker, que conhece a fila. Aqui a
    responsabilidade é decidir se o replay é legítimo.

    Recusa item já reprocessado: replay duplo reenviaria a mesma nota. É a falha mais
    cara possível neste sistema.
    """
    item = await travar_pendente(
        sessao, tenant_id=tenant_id, item_id=item_id, consumidor_id=consumidor_id
    )
    item.status = StatusDLQ.REPROCESSADO
    item.tentativas += 1
    item.reprocessado_em = datetime.now(UTC)
    await sessao.flush()
    return item


async def marcar_replay_falhou(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, item_id: uuid.UUID, erro: str
) -> ItemDLQ:
    """Desfaz a marca de reprocessado quando o replay falha.

    Sem isto, um replay que falhou ficaria marcado como bem-sucedido e o trabalho se
    perderia em silêncio.
    """
    item = await por_id(
        sessao, tenant_id=tenant_id, item_id=item_id, consumidor_id=QUALQUER_CONSUMIDOR
    )
    if item is None:
        raise ErroDLQ("item de DLQ não encontrado")
    item.status = StatusDLQ.PENDENTE
    item.erro = erro[:4000]
    await sessao.flush()
    return item


async def descartar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    consumidor_id: uuid.UUID | None,
) -> ItemDLQ:
    """Encerra o item sem refazer o trabalho. Só o pendente: o que já foi reprocessado ou descartado é recusado."""
    item = await travar_pendente(
        sessao, tenant_id=tenant_id, item_id=item_id, consumidor_id=consumidor_id
    )
    item.status = StatusDLQ.DESCARTADO
    await sessao.flush()
    return item
