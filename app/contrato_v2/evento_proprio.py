"""Base do `dados` tipado dos eventos com leiaute próprio da NF-e e da NFC-e no contrato v2."""

from __future__ import annotations

from abc import abstractmethod
from typing import Annotated, Any, ClassVar

from pydantic import AwareDatetime, BeforeValidator, Field
from pydantic_core import PydanticCustomError

from app.contrato_v2.tipos import SO_INTEIRO, Estrito
from app.nfe.evento_proprio import Conteudo, Contexto, TipoProprio, sequencia_a_cancelar


def _so_texto(valor: Any) -> Any:
    """O Pydantic leria um número como instante Unix."""
    if not isinstance(valor, str):
        raise PydanticCustomError("datetime_type", "data e hora em texto ISO 8601, com o fuso")
    return valor


#: Data e hora com fuso; só texto.
Instante = Annotated[AwareDatetime, BeforeValidator(_so_texto)]


class DadosProprios(Estrito):
    """Um corpo de evento: sabe qual evento é e, conferidas as regras da nota técnica, o que vai no `detEvento`."""

    TIPO: ClassVar[TipoProprio]

    @abstractmethod
    async def conteudo(self, contexto: Contexto) -> Conteudo: ...


class DadosCancelamento(DadosProprios):
    """Cancelamento de um evento pelo protocolo dele."""

    nProtEvento: str = Field(pattern=r"^[0-9]{15}$", description="protocolo do evento a cancelar")
    nSeqEvento: Annotated[int, Field(ge=1, le=99), SO_INTEIRO] | None = Field(
        default=None,
        description="sequência do evento a cancelar; só é preciso se ele foi registrado por outro sistema",
    )

    async def conteudo(self, contexto: Contexto) -> Conteudo:
        sequencia = await sequencia_a_cancelar(
            self.TIPO,
            contexto.sessao,
            contexto.documento,
            protocolo=self.nProtEvento,
            informada=self.nSeqEvento,
        )
        return Conteudo({"nProtEvento": self.nProtEvento}, sequencia=sequencia)


__all__ = ["DadosCancelamento", "DadosProprios", "Instante"]
