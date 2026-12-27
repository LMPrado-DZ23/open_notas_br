"""A sequência de numeração de cada modelo com motor próprio, para `GET /v2/{modelo}/series/{serie}` (ONB-003).

Só leitura. O contador é o que a emissão do modelo reserva: por emitente, modelo, série e ambiente
(`numeracao_identidade`), em todo modelo, inclusive no transporte.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ambiente import ambiente_fiscal
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.invoice import FiscalDocument
from app.db.models.numeracao import NumeracaoIdentidade
from app.nfe import numeracao


@dataclass(frozen=True, slots=True)
class Sequencia:
    proximo: int
    emitente: str | None
    tp_amb: str | None
    #: Os documentos do modelo que são desta sequência.
    filtro: tuple[ColumnElement[bool], ...]


async def sequencia(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    codigo: str,
    serie: int,
    cnpj: str | None,
    tp_amb: str | None,
) -> Sequencia:
    """A sequência pedida. Sem `cnpj` e `tp_amb`, só responde se a série tiver uma só."""
    filtros = [
        NumeracaoIdentidade.tenant_id == tenant_id,
        NumeracaoIdentidade.modelo == int(codigo),
        NumeracaoIdentidade.serie == serie,
    ]
    if cnpj is not None:
        filtros.append(NumeracaoIdentidade.cnpj_emitente == cnpj)
    if tp_amb is not None:
        filtros.append(NumeracaoIdentidade.ambiente == tp_amb)
    achadas = (
        await db.execute(
            select(NumeracaoIdentidade.cnpj_emitente, NumeracaoIdentidade.ambiente)
            .where(*filtros)
            .order_by(NumeracaoIdentidade.cnpj_emitente, NumeracaoIdentidade.ambiente)
        )
    ).all()
    if len(achadas) > 1:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"a série {serie} tem mais de uma sequência: informe `cnpj` e `ambiente`",
            detalhes=[
                {"campo": "cnpj, ambiente", "cnpj": emitente, "tp_amb": ambiente}
                for emitente, ambiente in achadas
            ],
        )
    if achadas:
        cnpj, tp_amb = achadas[0]
    # Sem linha da identidade, o piso da série ou 1 (`numeracao.proximo`).
    proximo = await numeracao.proximo(
        db, tenant_id, emitente=cnpj, ambiente=tp_amb, serie=serie, modelo=int(codigo)
    )
    filtro: list[ColumnElement[bool]] = [func.substr(FiscalDocument.chave, 21, 2) == codigo]
    if cnpj is not None:
        filtro.append(func.substr(FiscalDocument.chave, 7, 14) == cnpj)
    if tp_amb is not None:
        filtro.append(FiscalDocument.ambiente == ambiente_fiscal(tp_amb))
    return Sequencia(proximo, cnpj, tp_amb, tuple(filtro))


__all__ = ["Sequencia", "sequencia"]
