"""Numeração da NFCom por identidade fiscal: tenant + CNPJ emitente + modelo + série + ambiente.

A reserva é a mesma instrução atômica da `app.nfe.numeracao` (`INSERT .. 2 / ON CONFLICT + 1 / RETURNING`), com a
chave completa da tabela `numeracao_identidade` (migration 0049): duas emissões concorrentes recebem números
distintos sem `SELECT` antes, e um rollback devolve o número. Homologação e produção não compartilham sequência
(MOC NFCom 1.00a §7.1: bases separadas), e duas filiais do mesmo tenant também não (chave natural UF + CNPJ +
modelo + série + número, §2.1.4).
"""

from __future__ import annotations

import uuid

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.numeracao import NumeracaoIdentidade
from app.nfcom import MODELO


async def reservar(
    sessao: AsyncSession, tenant_id: uuid.UUID, *, cnpj: str, serie: int, ambiente: str
) -> int:
    """Reserva o próximo número da série no ambiente (`tpAmb` "1" ou "2"). Chamar na transação da emissão."""
    tabela = NumeracaoIdentidade.__table__
    comando = (
        insert(NumeracaoIdentidade)
        .values(
            tenant_id=tenant_id,
            cnpj_emitente=cnpj,
            modelo=int(MODELO),
            serie=serie,
            ambiente=ambiente,
            proximo_numero=2,
        )
        .on_conflict_do_update(
            constraint="uq_numeracao_identidade_chave",
            set_={"proximo_numero": tabela.c.proximo_numero + 1},
        )
        .returning(tabela.c.proximo_numero - 1)
    )
    return int((await sessao.execute(comando)).scalar_one())


__all__ = ["reservar"]
