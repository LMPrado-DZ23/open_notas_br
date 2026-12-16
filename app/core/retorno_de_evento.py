"""Envio de evento sem travar durante a rede: reserva da tentativa e retorno que não serve de prova.

**Reserva.** A trava do evento (advisory lock) só vale dentro da transação, e a rede não pode rodar com ela aberta.
Sem mais nada, duas requisições iguais ao mesmo tempo achariam a mesma linha pendente e as duas transmitiriam. Por
isso, sob a trava e antes da rede, a linha pendente é *reservada*: `reservado_ate` vai para `agora + RESERVA_DO_EVENTO`
e o commit grava a reserva (o mesmo desenho de `RESERVA_DE_ENTREGA` em `app/webhooks/service.py`). Quem acha linha
pendente com reserva vigente responde `IDEMPOTENCIA_EM_ANDAMENTO` sem enviar. A reserva é solta quando a tentativa
termina (resposta ou erro, porque aí nada dela está mais em voo) e vence sozinha se o processo cair: então o MESMO
evento pode ser reenviado, e o 631 do autorizador resolve a dúvida.

**Depois da rede**, a trava volta e a linha é relida: o desfecho já gravado por outra requisição nunca é sobrescrito.
A única troca permitida é a prova (135 com `procEvento` no XSD) no lugar de um 631 sem prova gravado por uma
reenvio que passou à frente.

**Retorno sem prova.** O autorizador respondeu (135/136 sem `procEvento` válido no XSD, retorno de outro evento,
`retEvento` ilegível): isso não vira aceite, mas o retorno bruto não se perde. Fica na linha pendente (`motivo`,
`cstat` nulo), para a consulta ou o operador resolverem.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Protocol

from lxml import etree
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente

MARCA = "retorno do autorizador sem prova (não é aceite): "
#: O retorno de um evento é pequeno; o teto só impede uma resposta absurda de inchar a linha.
LIMITE = 64_000
#: Quanto uma tentativa em mãos fica reservada. O timeout do transporte é de 30 s (`ClienteSefaz`) e a chamada não
#: tem nova tentativa: 3 minutos dão uma margem de seis vezes; só vence se o processo caiu no meio.
RESERVA_DO_EVENTO = timedelta(minutes=3)
CSTAT_DUPLICADO = frozenset({"631"})


def agora() -> datetime:
    """O relógio da reserva (os testes o movem em vez de dormir)."""
    return datetime.now(UTC)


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
    proc_evento: str | None
    reservado_ate: datetime | None


class _Resultado(Protocol):
    @property
    def registrado(self) -> bool: ...


def exigir_sem_reserva_vigente(linha: _Linha | None) -> None:
    """Linha pendente com reserva vigente é tentativa em voo: esta requisição não envia."""
    if linha is None or linha.cstat is not None or linha.reservado_ate is None:
        return
    if linha.reservado_ate > agora():
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe=(
                "este evento já está sendo enviado ao autorizador por outra requisição; nada foi reenviado. "
                "Repita o mesmo pedido em instantes para ver o desfecho"
            ),
        )


def reservar(linha: _Linha) -> None:
    """Reserva a tentativa; o commit que se segue a grava e solta a trava."""
    linha.reservado_ate = agora() + RESERVA_DO_EVENTO


async def _soltar(
    db: AsyncSession, linha: _Linha, retomar_trava: Callable[[], Awaitable[None]]
) -> None:
    """Fim de uma tentativa que não resolveu a linha: solta a reserva, sob a trava e com a linha relida."""
    await retomar_trava()
    await db.refresh(linha)
    if linha.cstat is None:
        linha.reservado_ate = None
        await db.commit()
    else:
        await db.rollback()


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
        linha.reservado_ate = None
        await db.commit()
        return
    await db.rollback()
    raise _concluida_por_outra()


async def retomar_e_reler(
    db: AsyncSession,
    linha: _Linha,
    retomar_trava: Callable[[], Awaitable[None]],
    *,
    prova: bool = False,
) -> None:
    """Depois da rede: retoma a trava e relê a linha. Se outra requisição já a resolveu, o desfecho dela vale e esta
    responde que o evento já foi concluído. Exceção: a prova (`prova`) substitui um 631 sem prova."""
    await retomar_trava()
    await db.refresh(linha)
    if linha.cstat is None:
        return
    if prova and linha.cstat in CSTAT_DUPLICADO and linha.proc_evento is None:
        return
    await db.rollback()
    raise _concluida_por_outra()


async def transmitir[R: _Resultado](
    db: AsyncSession,
    linha: _Linha,
    *,
    retomar_trava: Callable[[], Awaitable[None]],
    enviar: Callable[[], Awaitable[tuple[R, bytes | None]]],
) -> tuple[R, bytes | None]:
    """Envia e lê o desfecho SEM trava; a trava volta depois, com a linha relida e a reserva solta."""
    try:
        resultado, proc = await enviar()
    except RetornoSemProva as sem_prova:
        await guardar(db, linha, sem_prova, retomar_trava=retomar_trava)
        raise
    except Exception:
        await _soltar(db, linha, retomar_trava)
        raise
    await retomar_e_reler(
        db, linha, retomar_trava, prova=bool(resultado.registrado and proc is not None)
    )
    linha.reservado_ate = None
    return resultado, proc


@asynccontextmanager
async def concluindo(
    db: AsyncSession, linha: _Linha, retomar_trava: Callable[[], Awaitable[None]]
) -> AsyncIterator[None]:
    """Envolve a gravação do desfecho (campos, auditoria, commit): se ela falhar, nada do desfecho fica gravado e a
    reserva é solta, em vez de segurar a repetição pelo prazo inteiro."""
    try:
        yield
    except Exception:
        await db.rollback()
        await _soltar(db, linha, retomar_trava)
        raise
