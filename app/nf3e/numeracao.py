"""Reserva transacional do número da NF3e por tenant, CNPJ do emitente, série e `tpAmb`.

Uma instrução só (`INSERT ... ON CONFLICT DO UPDATE ... RETURNING`), como `app.nfe.numeracao`: dois workers
concorrentes recebem números distintos sem `SELECT` antes. Chamar dentro da transação da emissão — o
rollback devolve o número (rejeição local antes do envio não queima sequência), o commit o consome.
"""

from __future__ import annotations

import uuid

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.nf3e import NumeracaoNF3e

#: `TNF` do leiaute: `[1-9]{1}[0-9]{0,8}`.
NUMERO_MAXIMO = 999_999_999


class NumeracaoEsgotada(Exception):
    """A série chegou ao maior número que o leiaute aceita."""


async def reservar(
    sessao: AsyncSession, tenant_id: uuid.UUID, *, cnpj: str, serie: int, tp_amb: str
) -> int:
    """Reserva o próximo número da identidade e o devolve."""
    tabela = NumeracaoNF3e.__table__.c
    comando = (
        insert(NumeracaoNF3e)
        .values(tenant_id=tenant_id, cnpj=cnpj, serie=serie, tp_amb=tp_amb, proximo_numero=2)
        .on_conflict_do_update(
            constraint="uq_numeracao_nf3e_identidade",
            set_={"proximo_numero": tabela.proximo_numero + 1},
        )
        .returning(tabela.proximo_numero - 1)
    )
    numero = int(await sessao.scalar(comando) or 0)
    if numero > NUMERO_MAXIMO:
        raise NumeracaoEsgotada(f"série {serie} do CNPJ {cnpj} esgotou os {NUMERO_MAXIMO} números")
    return numero


__all__ = ["NUMERO_MAXIMO", "NumeracaoEsgotada", "reservar"]
