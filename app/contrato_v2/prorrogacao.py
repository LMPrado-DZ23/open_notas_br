"""`dados` da prorrogação da suspensão do ICMS (111500 a 111503) da NF-e no contrato v2: NT 2015.001 §6.1 e §7.1.

Regras em `app.nfe.prorrogacao`.
"""

from __future__ import annotations

from typing import Annotated, Any, ClassVar

from pydantic import Field, field_validator
from pydantic_core import PydanticCustomError

from app.contrato_v2.evento_proprio import DadosCancelamento, DadosProprios
from app.contrato_v2.tipos import SO_INTEIRO, Estrito
from app.nfe import prorrogacao
from app.nfe.evento_proprio import Conteudo, Contexto, TipoProprio


class ItemPedidoIn(Estrito):
    """Um item da NF-e e quanto dele se quer prorrogar."""

    numItem: Annotated[int, Field(ge=1, le=990), SO_INTEIRO] = Field(
        description="número do item na NF-e (`nItem`)"
    )
    qtdeItem_dec: str = Field(
        pattern=r"^(0|[1-9][0-9]{0,10})(\.[0-9]{1,4})?$",
        description="quantidade a prorrogar, em texto decimal, na unidade de comercialização e até a quantidade da NF-e",
    )


class DadosProrrogacaoIn(DadosProprios):
    """`dados` de `tipo: prorrogacao_1_prazo`."""

    TIPO: ClassVar[TipoProprio] = prorrogacao.PRORROGACAO_1

    itemPedido: list[ItemPedidoIn] = Field(
        min_length=1,
        max_length=990,
        description="itens a prorrogar; em Minas Gerais, todos os da NF-e, com a quantidade toda",
    )

    @field_validator("itemPedido")
    @classmethod
    def _sem_repetir(cls, itens: list[ItemPedidoIn]) -> list[ItemPedidoIn]:
        if len({item.numItem for item in itens}) != len(itens):
            raise PydanticCustomError("item_repetido", "cada numItem aparece uma vez")
        return itens

    async def conteudo(self, contexto: Contexto) -> Conteudo:
        itens = [(item.numItem, item.qtdeItem_dec) for item in self.itemPedido]
        return Conteudo(prorrogacao.pedido(self.TIPO, contexto, itens))


class DadosSegundaProrrogacaoIn(DadosProrrogacaoIn):
    """`dados` de `tipo: prorrogacao_2_prazo`."""

    TIPO: ClassVar[TipoProprio] = prorrogacao.PRORROGACAO_2


class DadosCancelamentoProrrogacaoIn(DadosCancelamento):
    """`dados` de `tipo: cancelamento_prorrogacao_1`."""

    TIPO: ClassVar[TipoProprio] = prorrogacao.CANCELAMENTO_1

    async def conteudo(self, contexto: Contexto) -> Conteudo:
        return Conteudo(
            await prorrogacao.cancelamento(
                self.TIPO, contexto, protocolo=self.nProtEvento, informada=self.nSeqEvento
            )
        )


class DadosCancelamentoSegundaProrrogacaoIn(DadosCancelamentoProrrogacaoIn):
    """`dados` de `tipo: cancelamento_prorrogacao_2`."""

    TIPO: ClassVar[TipoProprio] = prorrogacao.CANCELAMENTO_2


#: Remessa com dois itens prorrogados: o exemplo do OpenAPI e do guia.
EXEMPLO_PRORROGACAO: dict[str, Any] = {
    "tipo": "prorrogacao_1_prazo",
    "idempotencia": "remessa-2001-prazo-1",
    "dados": {
        "itemPedido": [
            {"numItem": 1, "qtdeItem_dec": "10"},
            {"numItem": 2, "qtdeItem_dec": "3.5"},
        ]
    },
}

__all__ = [
    "EXEMPLO_PRORROGACAO",
    "DadosCancelamentoProrrogacaoIn",
    "DadosCancelamentoSegundaProrrogacaoIn",
    "DadosProrrogacaoIn",
    "DadosSegundaProrrogacaoIn",
    "ItemPedidoIn",
]
