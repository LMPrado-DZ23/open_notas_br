"""Retorno de evento que o autorizador deu mas que não serve de prova.

O autorizador respondeu (135/136 sem `procEvento` válido no XSD, retorno de outro evento, `retEvento` ilegível):
isso não pode virar aceite, mas o retorno bruto não pode se perder. Ele fica na linha pendente (coluna `motivo`,
com `cstat` nulo), para a consulta ou o operador resolverem. Não há coluna própria: a linha pendente não tem
motivo, e não vale uma migração só para isso.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

from lxml import etree
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente

MARCA = "retorno do autorizador sem prova (não é aceite): "
#: O retorno de um evento é pequeno; o teto só impede uma resposta absurda de inchar a linha.
LIMITE = 64_000


class RetornoSemProva(ErroDeCliente):
    """`AUTORIZADOR_INACESSIVEL` (504) mantido pelo contrato, com o retorno bruto para gravar."""

    def __init__(self, *, detalhe: str, elemento: etree._Element) -> None:
        super().__init__(CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe=detalhe)
        self.bruto = etree.tostring(elemento, encoding="unicode")[:LIMITE]


def _concluida_por_outra() -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
        detalhe="outra requisição concluiu este mesmo evento enquanto esta aguardava; repita o pedido",
    )


class _Linha(Protocol):
    cstat: str | None
    motivo: str | None


async def guardar(
    db: AsyncSession,
    linha: _Linha,
    erro: RetornoSemProva,
    *,
    retomar_trava: Callable[[], Awaitable[None]],
) -> None:
    """Grava o retorno bruto na linha pendente, com a trava retomada e a linha relida.

    Se outra requisição já resolveu a linha, o resultado dela vale: nada é gravado por cima e a resposta é
    `IDEMPOTENCIA_EM_ANDAMENTO`.
    """
    await retomar_trava()
    await db.refresh(linha)
    if linha.cstat is None:
        linha.motivo = MARCA + erro.bruto
        await db.commit()
        return
    await db.rollback()
    raise _concluida_por_outra()


async def retomar_e_reler(
    db: AsyncSession, linha: _Linha, retomar_trava: Callable[[], Awaitable[None]]
) -> None:
    """Depois da rede: retoma a trava e relê a linha. Se outra requisição já a resolveu, o desfecho dela vale:
    nada é gravado por cima e esta responde que o evento já foi concluído."""
    await retomar_trava()
    await db.refresh(linha)
    if linha.cstat is not None:
        await db.rollback()
        raise _concluida_por_outra()
