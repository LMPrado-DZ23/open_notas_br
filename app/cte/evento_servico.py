"""Eventos do CT-e (modelo 57): cancelamento (110111) e carta de correção (110110).

O registro é o mesmo do CT-e OS (`app.cte.evento_registro`, com as regras e as fontes do MOC CT-e 4.00
citadas lá). Antes deste alinhamento o CT-e 57 tinha um registro próprio que divergia do MOC em três pontos:

- tratava **573** como duplicidade e aceite; no CT-e a duplicidade é **631** (Visão Geral §5, regra N16) e o
  573 nem existe na tabela do CT-e — um 573 virava "cancelado" no banco sem o fisco ter registrado nada;
- numerava o cancelamento com `max + 1`, então o segundo pedido saía com `nSeqEvento = 2`, que o autorizador
  recusa (§6.2.1, regra O01: sequência "permitida (=1)", rejeição 636);
- gravava o evento só depois da resposta: uma queda no meio deixava o evento possivelmente registrado no fisco
  e nenhum rastro aqui, e o pedido repetido transmitia de novo.

Este módulo só fixa o perfil do CT-e 57 (documento `cte`, endpoint do modelo 57, mensagens "CT-e", auditoria
`cte.evento`, circuito `cte-evento`) e mantém a assinatura de chamada antiga (`tipo_evento`, `justificativa`,
`correcoes`).
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.core.resiliencia import executar
from app.cte import autorizacao
from app.cte import evento as construtor
from app.cte import evento_registro as registro
from app.cte.evento import Correcao
from app.cte.evento_registro import (
    CSTAT_DUPLICADO,
    CSTAT_REGISTRADO,
    Cancelamento,
    CartaCorrecao,
    EventoRegistrado,
    Pedido,
)
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import NfeEvento
from app.db.models.tenant import Tenant
from app.nfe.transporte import TransporteSOAP

MODELO_CTE = "57"
TIPOS_DE_EVENTO = {construtor.TIPO_CANCELAMENTO, construtor.TIPO_CARTA_CORRECAO}

PERFIL = registro.PerfilEvento(
    tipo_documento="cte",
    modelo=MODELO_CTE,
    rotulo="CT-e",
    acao_auditoria="cte.evento",
    circuito="cte-evento",
    status_autorizado=frozenset(autorizacao.CSTAT_AUTORIZADA) | {"AUTORIZADA"},
)


async def _url_evento(db: AsyncSession, *, uf: str, ambiente: AmbienteFiscal) -> str:
    return await registro.url_evento(db, perfil=PERFIL, uf=uf, ambiente=ambiente)


def _pedido(
    tipo_evento: str, *, justificativa: str | None, correcoes: tuple[Correcao, ...]
) -> Pedido:
    if tipo_evento == construtor.TIPO_CANCELAMENTO:
        if not justificativa:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO, detalhe="cancelamento exige justificativa"
            )
        return Cancelamento(justificativa=justificativa)
    if not correcoes:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe="carta de correção exige correções")
    return CartaCorrecao(correcoes=correcoes)


async def registrar(
    db: AsyncSession,
    *,
    tenant: Tenant,
    transporte: TransporteSOAP,
    chave: str,
    tipo_evento: str,
    ambiente: str | None,
    justificativa: str | None = None,
    correcoes: tuple[Correcao, ...] = (),
) -> EventoRegistrado:
    """Registra o evento no autorizador e persiste a prova (evento assinado e `procEventoCTe`)."""
    pedido = _pedido(tipo_evento, justificativa=justificativa, correcoes=correcoes)
    return await registrar_pedido(
        db, tenant=tenant, transporte=transporte, chave=chave, pedido=pedido, ambiente=ambiente
    )


async def registrar_pedido(
    db: AsyncSession,
    *,
    tenant: Tenant,
    transporte: TransporteSOAP,
    chave: str,
    pedido: Pedido,
    ambiente: str | None = None,
    ao_reservar: Callable[[NfeEvento], None] | None = None,
    simulado: bool = False,
) -> EventoRegistrado:
    """O registro com o pedido já montado (cancelamento, carta de correção ou evento da prestação)."""
    # `travar` e `executar` são lidos deste módulo na hora da chamada: quem os troca aqui (teste) vale.
    return await registro.registrar(
        db,
        perfil=PERFIL,
        tenant=tenant,
        transporte=transporte,
        chave=chave,
        pedido=pedido,
        ambiente=ambiente,
        travar=travar,
        executar=executar,
        ao_reservar=ao_reservar,
        simulado=simulado,
    )


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_REGISTRADO",
    "PERFIL",
    "TIPOS_DE_EVENTO",
    "EventoRegistrado",
    "registrar",
    "registrar_pedido",
]
