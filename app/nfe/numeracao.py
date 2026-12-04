"""Numeração de documentos com chave por `tenant + série + modelo`, reservada no banco.

Por que uma tabela e não `max(numero)+1`: `max` em Python abre a janela clássica de corrida — duas emissões
leem o mesmo máximo e tentam o mesmo número. A SEFAZ rejeita duplicidade (cStat 204/539) e o prejuízo é do
emitente. Aqui a reserva é uma instrução só:

    INSERT ... VALUES (proximo = 2)
    ON CONFLICT (tenant, serie, modelo) DO UPDATE SET proximo = numeracao_nfe.proximo + 1
    RETURNING proximo - 1

O `ON CONFLICT` transforma o caso "primeira vez" e o caso "já existe" numa operação atômica: dois workers
concorrentes recebem números distintos, sem `SELECT` antes e sem retry.

`serie`/`modelo` fazem parte da chave porque a numeração da NF-e é **por série** (a SEFAZ controla faixa por
série/modelo), e séries diferentes não compartilham sequência.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.numeracao import NumeracaoNFe

MODELO_NFE = 55
MODELO_NFCE = 65
MODELO_CTE = 57
MODELO_MDFE = 58


async def reservar(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    serie: int = 1,
    modelo: int = MODELO_NFE,
) -> int:
    """Reserva o próximo número e o devolve. Chamar dentro da transação da emissão.

    Se a transação der rollback, o número volta a ficar disponível — o que é correto: número reservado por
    emissão que não aconteceu vira buraco na sequência e a SEFAZ questiona.
    """
    if serie < 1:
        raise ValueError("série deve ser >= 1")
    if modelo <= 0:
        raise ValueError("modelo deve ser positivo")

    comando = (
        insert(NumeracaoNFe)
        .values(tenant_id=tenant_id, serie=serie, modelo=modelo, proximo_numero=2)
        .on_conflict_do_update(
            index_elements=[NumeracaoNFe.tenant_id, NumeracaoNFe.serie, NumeracaoNFe.modelo],
            set_={"proximo_numero": NumeracaoNFe.__table__.c.proximo_numero + 1},
        )
        .returning(NumeracaoNFe.__table__.c.proximo_numero - 1)
    )
    numero = await sessao.scalar(comando)
    if numero is None:  # pragma: no cover - RETURNING sempre devolve linha
        raise RuntimeError("reserva de numeração não devolveu número")
    return int(numero)


async def proximo(
    sessao: AsyncSession, tenant_id: uuid.UUID, *, serie: int = 1, modelo: int = MODELO_NFE
) -> int:
    """Próximo número **sem** reservar (leitura para tela/relatório)."""
    valor = await sessao.scalar(
        select(NumeracaoNFe.proximo_numero).where(
            NumeracaoNFe.tenant_id == tenant_id,
            NumeracaoNFe.serie == serie,
            NumeracaoNFe.modelo == modelo,
        )
    )
    return int(valor) if valor is not None else 1
