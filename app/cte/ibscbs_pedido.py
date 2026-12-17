"""Conferência do IBS/CBS do pedido de CT-e pelas tabelas oficiais, antes do certificado, do número e da rede.

As regras são as de `app.cte.ibscbs.conferir_tabelas`, que o gerador repete ao montar o XML; aqui elas rodam sobre o
pedido da API, e todas as divergências de todos os itens voltam juntas em `422 REGRA_LEIAUTE`.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Protocol

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import em_brasilia
from app.cte import ibscbs as reforma
from app.cte.schemas import IbsCbsIn
from app.db.models.enums import AmbienteFiscal


class EmitenteDoPedido(Protocol):
    """O que as regras usam do emitente, igual no CT-e, no Simplificado e no CT-e OS."""

    @property
    def crt(self) -> str: ...
    @property
    def regime_ibscbs(self) -> str | None: ...
    @property
    def uf(self) -> str: ...


def conferir(
    itens: Iterable[tuple[int | None, IbsCbsIn | None]],
    *,
    emitente: EmitenteDoPedido,
    data_emissao: datetime,
    ambiente: AmbienteFiscal,
    modelo: str = "cte",
) -> None:
    """`itens`: (nItem, grupo); `None` no nItem para o CT-e e o CT-e OS, que têm um grupo só."""
    detalhes: list[dict[str, object]] = []
    for numero, grupo in itens:
        if grupo is None:
            continue
        try:
            reforma.conferir_tabelas(
                grupo.para_dominio(),
                emissao=em_brasilia(data_emissao).date(),
                homologacao=ambiente is AmbienteFiscal.HOMOLOGACAO,
                crt=emitente.crt,
                regime=emitente.regime_ibscbs,
                uf_emitente=emitente.uf,
                modelo=modelo,
            )
        except reforma.RecusaPelasTabelas as exc:
            item = {} if numero is None else {"item": numero}
            detalhes += [{**item, **detalhe} for detalhe in exc.detalhes]
    if detalhes:
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe=f"{len(detalhes)} divergência(s) no IBS/CBS; veja `detalhes`",
            detalhes=detalhes,
        )


__all__ = ["conferir"]
