"""`dados` dos eventos de entrega da NF-e no contrato v2: insucesso na entrega (110192) e o cancelamento dele (110193).

Os nomes são as tags do leiaute (NT 2023.005 §3.1 e §4.1). As regras ficam em `app.nfe.entrega`.
"""

from __future__ import annotations

from typing import Annotated, Any, ClassVar, Final, Literal, Self

from pydantic import Field, StringConstraints, model_validator
from pydantic_core import PydanticCustomError

from app.contrato_v2.evento_proprio import DadosCancelamento, DadosProprios, Instante
from app.contrato_v2.tipos import SO_INTEIRO
from app.core.fiscal import em_brasilia
from app.nfe import entrega
from app.nfe.evento import Detalhe
from app.nfe.evento_proprio import Conteudo, Contexto, TipoProprio

#: `TLatitude` e `TLongitude` do `tiposBasico_v1.03.xsd`: seis casas, em texto.
Latitude = Annotated[str, Field(pattern=r"^-?([0-9]|[1-8][0-9]|90)\.[0-9]{6}$")]
Longitude = Annotated[str, Field(pattern=r"^-?([0-9]|[1-9][0-9]|1[0-7][0-9]|180)\.[0-9]{6}$")]
#: 20 bytes em Base64: 28 caracteres, e o último antes do `=` só tem quatro bits.
HashDaImagem = Annotated[str, Field(pattern=r"^[A-Za-z0-9+/]{26}[AEIMQUYcgkosw048]=$")]
_HASH: Final = "SHA-1, em Base64, do texto formado pela chave de acesso da nota seguida da imagem em Base64; a imagem não é enviada"
MOTIVO_OUTROS: Final = "4"


def _instante(valor: Instante) -> str:
    return em_brasilia(valor).isoformat(timespec="seconds")


def _presentes(valores: dict[str, str | None]) -> Detalhe:
    return {tag: valor for tag, valor in valores.items() if valor is not None}


class DadosInsucessoEntregaIn(DadosProprios):
    """`dados` de `tipo: insucesso_entrega`."""

    TIPO: ClassVar[TipoProprio] = entrega.INSUCESSO

    dhTentativaEntrega: Instante = Field(
        description="fim da tentativa de entrega, ISO 8601 com fuso"
    )
    nTentativa: Annotated[int, Field(ge=0, le=999), SO_INTEIRO] | None = Field(
        default=None, description="número da tentativa"
    )
    tpMotivo: Literal["1", "2", "3", "4"] = Field(
        description="1 recebedor não encontrado, 2 recusa do recebedor, 3 endereço inexistente, 4 outros"
    )
    xJustMotivo: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=25, max_length=250)]
        | None
    ) = Field(default=None, description="justificativa, só com tpMotivo 4 e obrigatória nele")
    latGPS: Latitude | None = Field(default=None, description='latitude, texto como "-16.686891"')
    longGPS: Longitude | None = Field(
        default=None, description='longitude, texto como "-49.264794"'
    )
    hashTentativaEntrega: HashDaImagem = Field(description=_HASH)
    dhHashTentativaEntrega: Instante | None = Field(
        default=None, description="quando o hash foi gerado"
    )

    @model_validator(mode="after")
    def _justificativa_so_com_outros(self) -> Self:
        if (self.tpMotivo == MOTIVO_OUTROS) != (self.xJustMotivo is not None):
            raise PydanticCustomError(
                "justificativa_do_motivo",
                "xJustMotivo é obrigatória com tpMotivo 4 e não cabe nos outros motivos",
            )
        return self

    async def conteudo(self, contexto: Contexto) -> Conteudo:
        entrega.conferir_instantes(
            self.TIPO,
            (
                entrega.Instante(
                    "dhTentativaEntrega", self.dhTentativaEntrega, "P30-10 (821)", "2P30-10 (823)"
                ),
                entrega.Instante(
                    "dhHashTentativaEntrega",
                    self.dhHashTentativaEntrega,
                    "P37-10 (822)",
                    "2P36-10 (824)",
                ),
            ),
            contexto.nota,
            agora=contexto.agora,
        )
        gerado = self.dhHashTentativaEntrega
        return Conteudo(
            _presentes(
                {
                    "dhTentativaEntrega": _instante(self.dhTentativaEntrega),
                    "nTentativa": None if self.nTentativa is None else str(self.nTentativa),
                    "tpMotivo": self.tpMotivo,
                    "xJustMotivo": self.xJustMotivo,
                    "latGPS": self.latGPS,
                    "longGPS": self.longGPS,
                    "hashTentativaEntrega": self.hashTentativaEntrega,
                    "dhHashTentativaEntrega": None if gerado is None else _instante(gerado),
                }
            )
        )


class DadosCancelamentoInsucessoIn(DadosCancelamento):
    """`dados` de `tipo: cancelamento_insucesso`."""

    TIPO: ClassVar[TipoProprio] = entrega.CANCELAMENTO_INSUCESSO


#: Segunda tentativa, com o destinatário ausente: o exemplo do OpenAPI e do guia.
EXEMPLO_INSUCESSO: dict[str, Any] = {
    "tipo": "insucesso_entrega",
    "idempotencia": "pedido-1001-tentativa-2",
    "dados": {
        "dhTentativaEntrega": "2027-01-10T15:20:00-03:00",
        "nTentativa": 2,
        "tpMotivo": "1",
        "hashTentativaEntrega": "qUqP5cyxm6YcTAhz05Hph5gvu9M=",
    },
}

__all__ = [
    "EXEMPLO_INSUCESSO",
    "DadosCancelamentoInsucessoIn",
    "DadosInsucessoEntregaIn",
]
