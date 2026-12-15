"""Numeração da DC-e por quem assina: tenant + CNPJ + série + ambiente (`numeracao_dce`, migration 0055).

A reserva é a mesma instrução atômica da `app.nfe.numeracao` (`INSERT .. 2 / ON CONFLICT + 1 / RETURNING`): duas
emissões concorrentes recebem números distintos sem `SELECT` antes, e um rollback devolve o número. Homologação e
produção não compartilham sequência (Visão Geral §4.3.2: dois ambientes).
"""

from __future__ import annotations

import uuid

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.dce import NumeracaoDCe


async def reservar(
    sessao: AsyncSession, tenant_id: uuid.UUID, *, cnpj: str, serie: int, tp_amb: str
) -> int:
    """Reserva o próximo número da série no ambiente (`tpAmb` "1" ou "2"). Chamar na transação da emissão."""
    tabela = NumeracaoDCe.__table__
    comando = (
        insert(NumeracaoDCe)
        .values(tenant_id=tenant_id, cnpj=cnpj, serie=serie, tp_amb=tp_amb, proximo_numero=2)
        .on_conflict_do_update(
            constraint="uq_numeracao_dce_identidade",
            set_={"proximo_numero": tabela.c.proximo_numero + 1},
        )
        .returning(tabela.c.proximo_numero - 1)
    )
    return int((await sessao.execute(comando)).scalar_one())


__all__ = ["reservar"]
