"""Eventos de entrega da NF-e: insucesso na entrega (110192 e 110193, NT 2023.005 v1.02) e comprovante de entrega (110130 e
110131, NT 2021.001 v1.01), cada um com o seu cancelamento.

Só a NF-e tem (regra P12-30, 450), e quem gera é o emitente, quando a entrega não envolve CT-e. A imagem nunca entra
aqui: o leiaute leva só o hash dela. Coordenada, nome e documento de quem recebeu são dado pessoal, e nenhuma mensagem os repete.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.invoice import NfeEvento
from app.nfe.evento import (
    TP_CANCELAMENTO,
    TP_CANCELAMENTO_COMPROVANTE,
    TP_CANCELAMENTO_INSUCESSO,
    TP_COMPROVANTE,
    TP_INSUCESSO,
)
from app.nfe.evento_proprio import ORGAO_NACIONAL, ORGAO_SVRS, TipoProprio, emitida_em

_NORMA_INSUCESSO: Final = "NT 2023.005 v1.02"
_LEIAUTE_INSUCESSO: Final = "Insucesso na Entrega da NF-e 1.00"
INSUCESSO: Final = TipoProprio(
    codigo=TP_INSUCESSO,
    descricao="Insucesso na Entrega da NF-e",
    nome="o insucesso na entrega",
    norma=_NORMA_INSUCESSO,
    orgao=ORGAO_SVRS,
    leiaute=_LEIAUTE_INSUCESSO,
    max_sequencia=99,
    com_orgao_autor=True,
)
CANCELAMENTO_INSUCESSO: Final = TipoProprio(
    codigo=TP_CANCELAMENTO_INSUCESSO,
    descricao="Cancelamento Insucesso na Entrega da NF-e",
    nome="o cancelamento do insucesso na entrega",
    norma=_NORMA_INSUCESSO,
    orgao=ORGAO_SVRS,
    leiaute=_LEIAUTE_INSUCESSO,
    max_sequencia=99,
    com_orgao_autor=True,
    cancela=TP_INSUCESSO,
    regra_ausente="4P15-10 (459)",
    regra_unico="3P15-10 (573)",
    regra_protocolo="4P22-10 (460)",
)

_NORMA_COMPROVANTE: Final = "NT 2021.001 v1.01"
_LEIAUTE_COMPROVANTE: Final = "Comprovante de Entrega da NF-e 1.00"
COMPROVANTE: Final = TipoProprio(
    codigo=TP_COMPROVANTE,
    descricao="Comprovante de Entrega da NF-e",
    nome="o comprovante de entrega",
    norma=_NORMA_COMPROVANTE,
    orgao=ORGAO_NACIONAL,
    leiaute=_LEIAUTE_COMPROVANTE,
    max_sequencia=99,
    com_orgao_autor=True,
    com_tipo_autor=True,
)
CANCELAMENTO_COMPROVANTE: Final = TipoProprio(
    codigo=TP_CANCELAMENTO_COMPROVANTE,
    descricao="Cancelamento Comprovante de Entrega da NF-e",
    nome="o cancelamento do comprovante de entrega",
    norma=_NORMA_COMPROVANTE,
    orgao=ORGAO_NACIONAL,
    leiaute=_LEIAUTE_COMPROVANTE,
    max_sequencia=99,
    com_orgao_autor=True,
    com_tipo_autor=True,
    cancela=TP_COMPROVANTE,
    regra_ausente="4P15-10 (459)",
    regra_unico="3P15-10 (573)",
    regra_protocolo="4P23-10 (460)",
)


@dataclass(frozen=True, slots=True)
class Instante:
    """Uma data do evento, com a regra que recusa a posterior ao evento e a que recusa a anterior à nota."""

    campo: str
    valor: datetime | None
    depois: str
    antes: str


def conferir_instantes(
    tipo: TipoProprio, instantes: tuple[Instante, ...], nota: etree._Element, *, agora: datetime
) -> None:
    """A entrega e o hash acontecem entre a emissão da nota e o evento; a NT não dá tolerância."""
    emissao = emitida_em(nota)
    for instante in instantes:
        if instante.valor is None:
            continue
        if instante.valor > agora:
            raise tipo.recusa(instante.depois, f"{instante.campo} é posterior ao evento")
        if instante.valor < emissao:
            raise tipo.recusa(instante.antes, f"{instante.campo} é anterior à emissão da NF-e")


async def recusas_da_simulacao(
    sessao: AsyncSession, documento_id: uuid.UUID
) -> dict[str, tuple[str, str]]:
    """O que o autorizador recusaria por causa de evento de entrega ainda valendo: outro igual (825) e o cancelamento da
    nota (826).

    Só a simulação usa. No autorizador real o evento pode ter sido cancelado por outro sistema, e uma recusa local impediria
    cancelar a nota dentro do prazo: lá quem decide é ele.
    """
    gravados = (
        await sessao.execute(
            select(NfeEvento.tipo_evento, NfeEvento.sequencia).where(
                NfeEvento.fiscal_document_id == documento_id,
                NfeEvento.protocolo_evento.is_not(None),
            )
        )
    ).all()
    recusas: dict[str, tuple[str, str]] = {}
    for registro, cancelamento in (
        (INSUCESSO, CANCELAMENTO_INSUCESSO),
        (COMPROVANTE, CANCELAMENTO_COMPROVANTE),
    ):
        cancelados = {numero for tipo, numero in gravados if tipo == cancelamento.codigo}
        if any(tipo == registro.codigo and n not in cancelados for tipo, n in gravados):
            recusas[registro.codigo] = (
                "825",
                "Rejeição: Não permitido mais de um Evento deste tipo para a NF-e",
            )
            recusas[TP_CANCELAMENTO] = (
                "826",
                "Rejeição: Pedido de Cancelamento para NF-e com evento de registro de Entrega",
            )
    return recusas


__all__ = [
    "CANCELAMENTO_COMPROVANTE",
    "CANCELAMENTO_INSUCESSO",
    "COMPROVANTE",
    "INSUCESSO",
    "Instante",
    "conferir_instantes",
    "recusas_da_simulacao",
]
