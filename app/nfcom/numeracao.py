"""Numeração da NFCom por identidade fiscal: tenant + CNPJ emitente + modelo + série + ambiente.

A reserva é a do núcleo comum (`app.dfe_servicos.numeracao`): `INSERT .. 2 / ON CONFLICT + 1 / RETURNING` na
`numeracao_identidade` (migration 0049). Homologação e produção não compartilham sequência (MOC NFCom 1.00a §7.1),
e duas filiais do mesmo tenant também não (chave natural UF + CNPJ + modelo + série + número, §2.1.4).
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.dfe_servicos import numeracao as _nucleo
from app.nfcom import MODELO


async def reservar(
    sessao: AsyncSession, tenant_id: uuid.UUID, *, cnpj: str, serie: int, ambiente: str
) -> int:
    """Reserva o próximo número da série no ambiente (`tpAmb` "1" ou "2"). Chamar na transação da emissão."""
    return await _nucleo.reservar(
        sessao, tenant_id, modelo=MODELO, cnpj=cnpj, serie=serie, ambiente=ambiente
    )


__all__ = ["reservar"]
