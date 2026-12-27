"""`dados` dos eventos `conciliacao_financeira` (110750) e `cancelamento_conciliacao` (110751) do contrato v2.

Os nomes são as tags do leiaute (NT 2024.002 §3.1 e §4.1), com o valor em centavos. As regras de negócio ficam em
`app.nfe.econf`.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Self

from pydantic import BeforeValidator, Field, model_validator
from pydantic_core import PydanticCustomError

from app.contrato_v2.tipos import SO_INTEIRO, Centavos, Estrito
from app.core.identificadores import Cnpj
from app.nfe.econf import MAX_SEQUENCIA, Pagamento


def _so_data(valor: Any) -> Any:
    """O Pydantic leria um número como instante Unix: data de pagamento é só `AAAA-MM-DD`."""
    if not isinstance(valor, str) or len(valor) != 10:
        raise PydanticCustomError("date_type", "data no formato AAAA-MM-DD, sem hora nem fuso")
    return valor


Uf = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]


class DetPagEconfIn(Estrito):
    """Um pagamento recebido depois da emissão."""

    indPag: Annotated[str, Field(pattern=r"^[01]$")] | None = Field(
        default=None, description="0 à vista, 1 a prazo"
    )
    tPag: str = Field(
        pattern=r"^[0-9]{2}$",
        description="código da tabela de meios de pagamento do Portal da NF-e",
    )
    xPag: Annotated[str, Field(min_length=2, max_length=60)] | None = Field(
        default=None, description="descrição do meio; obrigatória com tPag 99"
    )
    vPag_cents: Centavos
    dPag: Annotated[date, BeforeValidator(_so_data)] = Field(
        description="data em que o pagamento se efetivou, AAAA-MM-DD"
    )
    CNPJPag: Cnpj | None = Field(
        default=None,
        description="estabelecimento que recebeu, se não é o emitente da nota; com UFPag",
    )
    UFPag: Uf | None = None
    CNPJIF: Cnpj | None = Field(
        default=None,
        description="instituição de pagamento, adquirente ou subadquirente; só com CNPJPag",
    )
    tBand: Annotated[str, Field(pattern=r"^[0-9]{2}$")] | None = Field(
        default=None, description="bandeira do cartão; só com CNPJPag"
    )
    cAut: Annotated[str, Field(min_length=1, max_length=128)] | None = Field(
        default=None, description="autorização da transação; só com CNPJPag"
    )
    CNPJReceb: Cnpj | None = Field(default=None, description="beneficiário; com UFReceb")
    UFReceb: Uf | None = None

    @model_validator(mode="after")
    def _grupos_do_xsd(self) -> Self:
        """No `e110750_v1.00.xsd`, `CNPJIF`, `tBand` e `cAut` só existem depois de `CNPJPag` e `UFPag`."""
        if (self.CNPJPag is None) != (self.UFPag is None):
            raise PydanticCustomError("grupo_incompleto", "CNPJPag e UFPag vão juntos")
        if (self.CNPJReceb is None) != (self.UFReceb is None):
            raise PydanticCustomError("grupo_incompleto", "CNPJReceb e UFReceb vão juntos")
        if self.CNPJPag is None and (self.CNPJIF or self.tBand or self.cAut):
            raise PydanticCustomError(
                "grupo_incompleto",
                "CNPJIF, tBand e cAut só cabem depois de CNPJPag e UFPag (e110750_v1.00.xsd): informe o estabelecimento "
                "que recebeu o pagamento, ou deixe esses campos de fora",
            )
        return self

    def pagamento(self) -> Pagamento:
        """As tags presentes, em texto e na ordem do XSD."""
        valores = {
            "indPag": self.indPag,
            "tPag": self.tPag,
            "xPag": self.xPag,
            "vPag": f"{self.vPag_cents // 100}.{self.vPag_cents % 100:02d}",
            "dPag": self.dPag.isoformat(),
            "CNPJPag": self.CNPJPag,
            "UFPag": self.UFPag,
            "CNPJIF": self.CNPJIF,
            "tBand": self.tBand,
            "cAut": self.cAut,
            "CNPJReceb": self.CNPJReceb,
            "UFReceb": self.UFReceb,
        }
        return {tag: valor for tag, valor in valores.items() if valor is not None}


class DadosConciliacaoIn(Estrito):
    """`dados` de `tipo: conciliacao_financeira`."""

    detPag: list[DetPagEconfIn] = Field(min_length=1, max_length=100)


class DadosCancelamentoConciliacaoIn(Estrito):
    """`dados` de `tipo: cancelamento_conciliacao`."""

    nProtEvento: str = Field(
        pattern=r"^[0-9]{15}$", description="protocolo da conciliação a cancelar"
    )
    nSeqEvento: Annotated[int, Field(ge=1, le=MAX_SEQUENCIA), SO_INTEIRO] | None = Field(
        default=None,
        description="sequência da conciliação; só é preciso se ela foi registrada por outro sistema",
    )


#: Modelo de `dados` por tipo de evento; o tipo fora daqui leva só texto.
DADOS_POR_TIPO: dict[str, type[Estrito]] = {
    "conciliacao_financeira": DadosConciliacaoIn,
    "cancelamento_conciliacao": DadosCancelamentoConciliacaoIn,
}

#: Parcela do crediário paga por PIX: o exemplo do OpenAPI, da coleção Postman e do guia.
EXEMPLO: dict[str, Any] = {
    "tipo": "conciliacao_financeira",
    "idempotencia": "crediario-1001-parcela-1",
    "dados": {"detPag": [{"indPag": "1", "tPag": "17", "vPag_cents": 15000, "dPag": "2027-01-10"}]},
}

__all__ = [
    "DADOS_POR_TIPO",
    "EXEMPLO",
    "DadosCancelamentoConciliacaoIn",
    "DadosConciliacaoIn",
    "DetPagEconfIn",
]
