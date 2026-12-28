"""`dados` da prorrogação da suspensão do ICMS (111500 a 111503) da NF-e no contrato v2: NT 2015.001 §6.1 e §7.1.

Regras em `app.nfe.prorrogacao`.
"""

from __future__ import annotations

from typing import Annotated, Any, ClassVar

from lxml import etree
from pydantic import BaseModel, Field, field_validator
from pydantic_core import PydanticCustomError

from app.contrato_v2.evento_proprio import DadosCancelamento, DadosProprios
from app.contrato_v2.tipos import SO_INTEIRO, Estrito
from app.nfe import prorrogacao
from app.nfe.evento_proprio import NS, Conteudo, Contexto, TipoProprio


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
        detalhe = await prorrogacao.cancelamento(
            self.TIPO, contexto, protocolo=self.nProtEvento, informada=self.nSeqEvento
        )
        return Conteudo(detalhe, pedido_cancelado=str(detalhe["idPedidoCancelado"]))


class DadosCancelamentoSegundaProrrogacaoIn(DadosCancelamentoProrrogacaoIn):
    """`dados` de `tipo: cancelamento_prorrogacao_2`."""

    TIPO: ClassVar[TipoProprio] = prorrogacao.CANCELAMENTO_2


class RespostaDoItemOut(BaseModel):
    numItem: str | None = None
    statPedido: str | None = Field(default=None, description="1 deferido; 2 indeferido")
    justStatus: str | None = Field(
        default=None, description="justificativa do Fisco, pelo código da NT 2015.001 (P25)"
    )
    justStaOutra: str | None = Field(
        default=None, description="justificativa em texto, fora dos códigos"
    )


class RespostaDoFiscoOut(BaseModel):
    """O evento com que o Fisco respondeu a prorrogação ou o cancelamento dela (411500 a 411503)."""

    tpEvento: str | None = None
    nSeqEvento: str | None = None
    dhEvento: str | None = None
    nProt: str | None = None
    statPrazo: str | None = Field(
        default=None, description="na prorrogação: 0 pedido fora do prazo; 1 dentro do prazo"
    )
    itemPedido: list[RespostaDoItemOut] = Field(
        default_factory=list, description="na prorrogação: a resposta a cada item"
    )
    statCancPedido: str | None = Field(
        default=None, description="no cancelamento: 1 deferido; 2 indeferido"
    )
    justStatus: str | None = Field(
        default=None,
        description="no cancelamento: justificativa do Fisco, pelo código da NT 2015.001 (P29)",
    )
    justStaOutra: str | None = Field(
        default=None, description="no cancelamento: justificativa em texto, fora dos códigos"
    )

    @classmethod
    def do_xml(cls, raiz: etree._Element) -> RespostaDoFiscoOut:
        inf, ret = f"{{{NS}}}evento/{{{NS}}}infEvento", f"{{{NS}}}retEvento/{{{NS}}}infEvento"
        prorrogacao_ = f"{inf}/{{{NS}}}detEvento/{{{NS}}}respPedido"
        cancelamento = f"{inf}/{{{NS}}}detEvento/{{{NS}}}respCancPedido"
        return cls(
            tpEvento=raiz.findtext(f"{inf}/{{{NS}}}tpEvento"),
            nSeqEvento=raiz.findtext(f"{inf}/{{{NS}}}nSeqEvento"),
            dhEvento=raiz.findtext(f"{inf}/{{{NS}}}dhEvento"),
            nProt=raiz.findtext(f"{ret}/{{{NS}}}nProt"),
            statPrazo=raiz.findtext(f"{prorrogacao_}/{{{NS}}}statPrazo"),
            itemPedido=[
                RespostaDoItemOut(
                    numItem=item.get("numItem"),
                    statPedido=item.findtext(f"{{{NS}}}statPedido"),
                    justStatus=item.findtext(f"{{{NS}}}justStatus"),
                    justStaOutra=item.findtext(f"{{{NS}}}justStaOutra"),
                )
                for item in raiz.iterfind(f"{prorrogacao_}/{{{NS}}}itemPedido")
            ],
            statCancPedido=raiz.findtext(f"{cancelamento}/{{{NS}}}statCancPedido"),
            justStatus=raiz.findtext(f"{cancelamento}/{{{NS}}}justStatus"),
            justStaOutra=raiz.findtext(f"{cancelamento}/{{{NS}}}justStaOutra"),
        )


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
    "RespostaDoFiscoOut",
    "RespostaDoItemOut",
]
