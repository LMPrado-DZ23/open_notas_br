"""Reserva transacional do número do BP-e por tenant, CNPJ do emitente, série e `tpAmb` (migration 0052).

Uma instrução só (`INSERT ... ON CONFLICT DO UPDATE ... RETURNING`), como `app.nfe.numeracao`: dois workers
concorrentes recebem números distintos sem `SELECT` antes. Chamar dentro da transação da emissão — o rollback devolve
o número (recusa local antes do envio não queima sequência), o commit o consome.

Série esgotada: o `UPDATE` do conflito só acontece abaixo do teto (`TNF`, `[1-9][0-9]{0,8}`), então nada é gravado e
não há linha de volta — recusa antes de escrever.
"""

from __future__ import annotations

import uuid

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.bpe import NumeracaoBPe

#: `TNF` do leiaute: `[1-9]{1}[0-9]{0,8}`.
NUMERO_MAXIMO = 999_999_999


async def reservar(
    sessao: AsyncSession, tenant_id: uuid.UUID, *, cnpj: str, serie: int, tp_amb: str
) -> int:
    """Reserva o próximo número da identidade e o devolve."""
    tabela = NumeracaoBPe.__table__.c
    comando = (
        insert(NumeracaoBPe)
        .values(tenant_id=tenant_id, cnpj=cnpj, serie=serie, tp_amb=tp_amb, proximo_numero=2)
        .on_conflict_do_update(
            constraint="uq_numeracao_bpe_identidade",
            set_={"proximo_numero": tabela.proximo_numero + 1},
            where=tabela.proximo_numero <= NUMERO_MAXIMO,
        )
        .returning(tabela.proximo_numero - 1)
    )
    numero = await sessao.scalar(comando)
    if numero is None:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"a série {serie} do CNPJ {cnpj} usou os {NUMERO_MAXIMO} números do leiaute: use outra série",
        )
    return int(numero)


__all__ = ["NUMERO_MAXIMO", "reservar"]
