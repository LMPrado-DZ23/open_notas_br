"""`dados` do evento `ator_interessado` (110150) da NF-e no contrato v2: NT 2020.007 §3.1. Regras em `app.nfe.ator_interessado`."""

from __future__ import annotations

from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from app.contrato_v2.evento_proprio import DadosProprios
from app.contrato_v2.tipos import Estrito
from app.core.identificadores import Cnpj
from app.core.ufs import siglas
from app.nfe import ator_interessado
from app.nfe.ator_recebido import Autorizacao
from app.nfe.evento_proprio import Conteudo, Contexto, TipoProprio


class AutorizadoIn(Estrito):
    """Quem passa a poder baixar o XML: um CNPJ ou um CPF."""

    CNPJ: Cnpj | None = None
    CPF: Annotated[str, Field(pattern=r"^[0-9]{11}$")] | None = None

    @model_validator(mode="after")
    def _um_so(self) -> Self:
        if (self.CNPJ is None) == (self.CPF is None):
            raise PydanticCustomError("cnpj_ou_cpf", "informe CNPJ ou CPF, um só")
        return self

    def tag_e_documento(self) -> tuple[str, str]:
        return ("CPF", self.CPF or "") if self.CNPJ is None else ("CNPJ", self.CNPJ)


class DadosAtorInteressadoIn(DadosProprios):
    """`dados` de `tipo: ator_interessado`."""

    TIPO: ClassVar[TipoProprio] = ator_interessado.ATOR_INTERESSADO

    autXML: AutorizadoIn = Field(description="transportador autorizado a baixar o XML da NF-e")
    tpAutorizacao: Literal["0", "1"] = Field(
        description=(
            "1 permite que o transportador autorize subcontratado ou redespachado, e o evento sai com a declaração do "
            "leiaute (`xCondUso`); 0 não permite"
        )
    )

    async def conteudo(self, contexto: Contexto) -> Conteudo:
        tag, documento = self.autXML.tag_e_documento()
        ator_interessado.conferir_autorizado(
            contexto.nota,
            tag,
            documento,
            eventos=await ator_interessado.autorizados_na_emitida(contexto),
        )
        return Conteudo(ator_interessado.detalhe(tag, documento, self.tpAutorizacao))


class DadosAtorRecebidoIn(Estrito):
    """`dados` de `tipo: ator_interessado` sobre a NF-e recebida (`tpAutor` 2 ou 3, que o motor lê da nota)."""

    autXML: AutorizadoIn = Field(description="transportador autorizado a baixar o XML da NF-e")
    tpAutorizacao: Literal["0", "1"] | None = Field(
        default=None,
        description=(
            "obrigatório para o destinatário, proibido para o transportador: 1 permite que o autorizado autorize "
            "subcontratado ou redespachado, com a declaração do leiaute (`xCondUso`); 0 não permite"
        ),
    )
    ufAutor: Annotated[str, Field(pattern=r"^[A-Z]{2}$")] | None = Field(
        default=None,
        description="UF de quem gera o evento; só é preciso quando a nota não a traz (transportador)",
    )

    @field_validator("ufAutor")
    @classmethod
    def _uf_existe(cls, valor: str | None) -> str | None:
        if valor is not None and valor not in siglas():
            raise PydanticCustomError("uf", "UF inexistente")
        return valor

    def autorizacao(self) -> Autorizacao:
        tag, documento = self.autXML.tag_e_documento()
        return Autorizacao(tag, documento, self.tpAutorizacao, self.ufAutor)


#: Transportadora escolhida depois da emissão: o exemplo do OpenAPI e do guia.
EXEMPLO_ATOR: dict[str, Any] = {
    "tipo": "ator_interessado",
    "idempotencia": "pedido-1001-transportadora",
    "dados": {"autXML": {"CNPJ": "11444777000161"}, "tpAutorizacao": "0"},
}

__all__ = ["EXEMPLO_ATOR", "AutorizadoIn", "DadosAtorInteressadoIn", "DadosAtorRecebidoIn"]
