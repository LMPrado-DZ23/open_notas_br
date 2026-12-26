"""Tentativa de emissão de NFS-e "em voo": a fatura e o número da DPS (ou do RPS) vão ao banco antes da rede.

O mesmo desenho do CT-e e do MDF-e (`app/api/v1/transportes_transmissao.py`) e da reserva do evento
(`app/core/retorno_de_evento.py`), com o que a fatura já tem, sem coluna nova:

- **antes da rede**, a fatura fica `PROCESSANDO` com o evento `envio_iniciado`: o identificador que o autorizador
  conhece (`id_dps` no nacional; município, RPS e prestador no ABRASF) e o XML assinado que vai sair. O commit confirma
  tudo e solta as travas. Se o processo cair depois de a SEFIN ou o município autorizar, o registro existe e a
  reconciliação acha a nota pelo identificador;
- **enquanto a tentativa vale** (`RESERVA`), quem repete o pedido recebe `IDEMPOTENCIA_EM_ANDAMENTO` e nada é enviado;
- **vencida**, a repetição consulta antes de qualquer reenvio e, se o autorizador afirma que não conhece o documento,
  manda o **mesmo** XML (mesma DPS, mesmo RPS): o autorizador não gera duas notas para o mesmo identificador;
- **depois da rede**, a fatura é relida com trava. O `id` do evento é a identidade da tentativa: só quem ainda é o dono
  grava falha ou dúvida; a nota autorizada é gravada sempre, porque ela existe.

`timeout_ambiguo` encerra a tentativa sem desfecho: a fatura segue `PROCESSANDO` e a reconciliação (rota ou varredor)
pergunta pela nota.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice, InvoiceEvent

ENVIO_INICIADO = "envio_iniciado"
SEM_DESFECHO = "timeout_ambiguo"
#: Os dois eventos que guardam o identificador da tentativa em `requisicao`.
EVENTOS = (SEM_DESFECHO, ENVIO_INICIADO)
#: Quanto vale uma tentativa em mãos. O pior caso da SEFIN são três chamadas de 105 s (15 s de conexão e 90 s de
#: leitura: envio, consulta da DPS e download da nota); 10 minutos cobrem com folga e ficam abaixo dos 15 minutos de
#: `IDADE_MINIMA_RECONCILIACAO`, então o varredor nunca pega uma tentativa vigente.
RESERVA = timedelta(minutes=10)


@dataclass(frozen=True, slots=True)
class Tentativa:
    """A última tentativa gravada de uma fatura."""

    evento_id: uuid.UUID
    requisicao: dict[str, Any]
    #: O XML assinado que saiu; `None` na tentativa que não o guardou (lote, substituição gravada antes de 2026-12-26,
    #: anterior a este desenho).
    xml: str | None
    #: O último evento é o `envio_iniciado`: ninguém gravou desfecho nenhum ainda.
    em_voo: bool
    #: Dentro de `RESERVA`, pelo relógio do banco.
    recente: bool


async def ultimas(
    sessao: AsyncSession, invoice_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, Tentativa]:
    """A tentativa mais recente de cada fatura, numa consulta só; fatura sem tentativa com identificador fica de fora."""
    if not invoice_ids:
        return {}
    linhas = (
        await sessao.execute(
            select(InvoiceEvent, InvoiceEvent.created_at > func.now() - RESERVA)
            .where(
                InvoiceEvent.invoice_id.in_(invoice_ids),
                InvoiceEvent.tipo.in_(EVENTOS),
                InvoiceEvent.requisicao.is_not(None),
            )
            .order_by(InvoiceEvent.created_at.desc(), InvoiceEvent.id)
        )
    ).all()
    por_fatura: dict[uuid.UUID, list[Any]] = {}
    for evento, recente in linhas:
        por_fatura.setdefault(evento.invoice_id, []).append((evento, recente))
    return {fatura: _tentativa(eventos) for fatura, eventos in por_fatura.items()}


def _tentativa(linhas: list[Any]) -> Tentativa:
    evento, recente = linhas[0]
    requisicao = dict(evento.requisicao or {})
    # O evento sem desfecho repete a `requisicao` do envio dele, e só o envio tem o XML.
    xml = next(
        (e.xml_evento for e, _ in linhas if e.xml_evento and e.requisicao == requisicao),
        None,
    )
    return Tentativa(
        evento_id=evento.id,
        requisicao=requisicao,
        xml=xml,
        em_voo=evento.tipo == ENVIO_INICIADO,
        recente=bool(recente),
    )


async def ultima(sessao: AsyncSession, invoice_id: uuid.UUID) -> Tentativa | None:
    """A tentativa mais recente da fatura, ou `None` se nenhuma guardou o identificador."""
    return (await ultimas(sessao, [invoice_id])).get(invoice_id)


async def iniciar(
    sessao: AsyncSession,
    invoice: Invoice,
    *,
    requisicao: dict[str, Any],
    xml: str | None,
    mensagem: str,
) -> uuid.UUID:
    """Grava a tentativa em voo e **confirma**: daqui até a resposta nada fica travado no banco.

    Devolve o `id` do evento, que identifica o dono da tentativa.
    """
    invoice.status = StatusFatura.PROCESSANDO
    # A retomada não muda o status: sem isto a idade da fatura seria a da primeira tentativa, e o varredor a pegaria
    # no meio deste envio.
    invoice.updated_at = datetime.now(UTC)
    evento = InvoiceEvent(
        tenant_id=invoice.tenant_id,
        invoice_id=invoice.id,
        tipo=ENVIO_INICIADO,
        status="enviando",
        mensagem=mensagem,
        requisicao=requisicao,
        xml_evento=xml,
        # A hora da reserva é a de agora, não a do começo da transação (que já abriu o certificado e montou o XML).
        created_at=func.clock_timestamp(),
    )
    sessao.add(evento)
    await sessao.commit()
    return evento.id


def em_andamento(detalhe: str) -> ErroDeCliente:
    return ErroDeCliente(CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO, detalhe=detalhe)


def exigir_vencida(tentativa: Tentativa) -> None:
    """Tentativa vigente não é repetida: 409, sem nenhuma chamada ao autorizador."""
    if tentativa.recente:
        raise em_andamento(
            "a emissão desta fatura já foi enviada por outra requisição e o desfecho ainda não é conhecido; nada foi "
            "reenviado. Repita o mesmo pedido em alguns minutos ou consulte em POST /v1/emissoes/{id}/reconciliar"
        )


def concluida_por_outra() -> ErroDeCliente:
    return em_andamento(
        "outra requisição concluiu ou retomou esta emissão enquanto esta aguardava o autorizador; repita o pedido "
        "para ver o desfecho"
    )


__all__ = [
    "ENVIO_INICIADO",
    "EVENTOS",
    "RESERVA",
    "SEM_DESFECHO",
    "Tentativa",
    "concluida_por_outra",
    "em_andamento",
    "exigir_vencida",
    "iniciar",
    "ultima",
    "ultimas",
]
