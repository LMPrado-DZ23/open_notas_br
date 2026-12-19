"""Numeração por identidade fiscal: tenant + CNPJ emitente + modelo + série + ambiente (`numeracao_identidade`).

A reserva é a mesma instrução atômica da `app.nfe.numeracao` (`INSERT .. 2 / ON CONFLICT + 1 / RETURNING`), com a
chave completa da tabela (migration 0049): duas emissões concorrentes recebem números distintos sem `SELECT` antes,
e um rollback devolve o número. Homologação e produção não compartilham sequência (§7.1 dos MOC: bases separadas),
e duas filiais do mesmo tenant também não (chave natural UF + CNPJ + modelo + série + número, §2.1.4). Serve à NFCom, à
NF3e, à NFAg, à NFGás e à DC-e (nela, o CNPJ é o de quem assina: NT 2024.001 §3.1).

Série esgotada: o `UPDATE` do conflito só acontece abaixo do teto (`TNF`, `[1-9][0-9]{0,8}`), então nada é gravado e não
há linha de volta: recusa antes de escrever.
"""

from __future__ import annotations

import uuid

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.erro_seguro import cnpj_recebido
from app.db.models.numeracao import NumeracaoIdentidade

#: `TNF` dos leiautes: `[1-9]{1}[0-9]{0,8}`.
NUMERO_MAXIMO = 999_999_999
#: `TAmb`: 1 produção, 2 homologação.
TP_AMB = frozenset({"1", "2"})


async def reservar(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    modelo: str,
    cnpj: str,
    serie: int,
    ambiente: str,
) -> int:
    """Reserva o próximo número da série no ambiente (`tpAmb` "1" ou "2"). Chamar na transação da emissão."""
    if ambiente not in TP_AMB:
        raise ValueError(f"tpAmb {ambiente!r} fora do leiaute (TAmb: 1 ou 2)")
    tabela = NumeracaoIdentidade.__table__
    comando = (
        insert(NumeracaoIdentidade)
        .values(
            tenant_id=tenant_id,
            cnpj_emitente=cnpj,
            modelo=int(modelo),
            serie=serie,
            ambiente=ambiente,
            proximo_numero=2,
        )
        .on_conflict_do_update(
            constraint="uq_numeracao_identidade_chave",
            set_={"proximo_numero": tabela.c.proximo_numero + 1},
            where=tabela.c.proximo_numero <= NUMERO_MAXIMO,
        )
        .returning(tabela.c.proximo_numero - 1)
    )
    numero = await sessao.scalar(comando)
    if numero is None:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"a série {serie} do CNPJ {cnpj_recebido(cnpj)} usou os {NUMERO_MAXIMO} números do leiaute: use outra série",
        )
    return int(numero)


__all__ = ["NUMERO_MAXIMO", "TP_AMB", "reservar"]
