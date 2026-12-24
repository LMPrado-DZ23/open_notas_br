"""Borda HTTP comum do CT-e (57) e do CT-e OS (67): tipos do XSD, endereço, local, componente e ICMS.

Os formatos e tamanhos são os do `cteTiposBasico_v4.00.xsd`; dinheiro entra como `Decimal` com as casas do
leiaute (nada de arredondar) e o erro sai como 422 de campo antes do gerador. O domínio correspondente fica em
`app.cte.comum`.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field

from app.contrato_v2.tipos import Estrito
from app.cte.comum import (
    Componente,
    Desoneracao,
    Endereco,
    Icms00,
    Icms20,
    Icms45,
    Icms60,
    Icms90,
    IcmsOutraUF,
    IcmsSN,
    Local,
)

#: Siglas de `TUF_sem_EX` (emitente e endereços); `TUf` acrescenta `EX` (exterior).
UF = Literal[
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA", "PB",
    "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO",
]  # fmt: skip
UF_OU_EXTERIOR = UF | Literal["EX"]

#: `TDec_1302`: até 13 inteiros e 2 decimais.
Dinheiro = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=2)]
#: `TDec_1302Opc`: como `TDec_1302`, sem o zero.
DinheiroPositivo = Annotated[Decimal, Field(gt=0, max_digits=15, decimal_places=2)]
#: `TDec_0302`: até 3 inteiros e 2 decimais (alíquotas e percentuais de redução).
Percentual = Annotated[Decimal, Field(ge=0, max_digits=5, decimal_places=2)]
#: `TDec_1104`: até 11 inteiros e 4 decimais.
Quantidade = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=4)]
Texto60 = Annotated[str, Field(min_length=2, max_length=60)]
Municipio = Annotated[str, Field(pattern=r"^[0-9]{7}$")]
#: `cBenef`: 8 ou 10 caracteres visíveis (`[!-ÿ]{8}|[!-ÿ]{10}` no XSD).
CodigoBeneficio = Annotated[str, Field(pattern=r"^([!-ÿ]{8}|[!-ÿ]{10})$")]


class EnderecoIn(Estrito):
    logradouro: Texto60
    numero: str = Field(min_length=1, max_length=60)
    complemento: str | None = Field(default=None, min_length=1, max_length=60)
    bairro: Texto60
    municipio_ibge: Municipio
    municipio: Texto60
    uf: UF
    cep: str | None = Field(default=None, pattern=r"^[0-9]{8}$")

    def para_dominio(self) -> Endereco:
        return Endereco(
            logradouro=self.logradouro,
            numero=self.numero,
            complemento=self.complemento,
            bairro=self.bairro,
            municipio_ibge=self.municipio_ibge,
            municipio=self.municipio,
            uf=self.uf,
            cep=self.cep,
        )


class LocalIn(Estrito):
    municipio_ibge: Municipio
    municipio: Texto60
    uf: UF_OU_EXTERIOR

    def para_dominio(self) -> Local:
        return Local(municipio_ibge=self.municipio_ibge, municipio=self.municipio, uf=self.uf)


class ComponenteIn(Estrito):
    nome: str = Field(min_length=1, max_length=15)
    valor: Dinheiro

    def para_dominio(self) -> Componente:
        return Componente(nome=self.nome, valor=self.valor)


class DesoneracaoIn(Estrito):
    """`vICMSDeson` e `cBenef`: o XSD exige os dois juntos."""

    valor: Dinheiro
    codigo_beneficio: CodigoBeneficio

    def para_dominio(self) -> Desoneracao:
        return Desoneracao(valor=self.valor, codigo_beneficio=self.codigo_beneficio)


def _desoneracao(desoneracao: DesoneracaoIn | None) -> Desoneracao | None:
    return desoneracao.para_dominio() if desoneracao else None


class Icms00In(Estrito):
    grupo: Literal["ICMS00"]
    base: Dinheiro
    aliquota: Percentual
    valor: Dinheiro

    def para_dominio(self) -> Icms00:
        return Icms00(base=self.base, aliquota=self.aliquota, valor=self.valor)


class Icms20In(Estrito):
    grupo: Literal["ICMS20"]
    reducao_base: Percentual
    base: Dinheiro
    aliquota: Percentual
    valor: Dinheiro
    desoneracao: DesoneracaoIn | None = None

    def para_dominio(self) -> Icms20:
        return Icms20(
            reducao_base=self.reducao_base,
            base=self.base,
            aliquota=self.aliquota,
            valor=self.valor,
            desoneracao=_desoneracao(self.desoneracao),
        )


class Icms45In(Estrito):
    grupo: Literal["ICMS45"]
    cst: Literal["40", "41", "51"]
    desoneracao: DesoneracaoIn | None = None

    def para_dominio(self) -> Icms45:
        return Icms45(cst=self.cst, desoneracao=_desoneracao(self.desoneracao))


class Icms60In(Estrito):
    """ICMS cobrado por substituição tributária: só no CT-e 57."""

    grupo: Literal["ICMS60"]
    base_st_retido: Dinheiro
    valor_st_retido: Dinheiro
    aliquota_st_retido: Percentual
    credito: Dinheiro | None = None
    desoneracao: DesoneracaoIn | None = None

    def para_dominio(self) -> Icms60:
        return Icms60(
            base_st_retido=self.base_st_retido,
            valor_st_retido=self.valor_st_retido,
            aliquota_st_retido=self.aliquota_st_retido,
            credito=self.credito,
            desoneracao=_desoneracao(self.desoneracao),
        )


class Icms90In(Estrito):
    grupo: Literal["ICMS90"]
    reducao_base: Percentual | None = None
    base: Dinheiro
    aliquota: Percentual
    valor: Dinheiro
    credito: Dinheiro | None = None
    desoneracao: DesoneracaoIn | None = None

    def para_dominio(self) -> Icms90:
        return Icms90(
            base=self.base,
            aliquota=self.aliquota,
            valor=self.valor,
            reducao_base=self.reducao_base,
            credito=self.credito,
            desoneracao=_desoneracao(self.desoneracao),
        )


class IcmsOutraUFIn(Estrito):
    grupo: Literal["ICMSOutraUF"]
    reducao_base: Percentual | None = None
    base: Dinheiro
    aliquota: Percentual
    valor: Dinheiro
    desoneracao: DesoneracaoIn | None = None

    def para_dominio(self) -> IcmsOutraUF:
        return IcmsOutraUF(
            base=self.base,
            aliquota=self.aliquota,
            valor=self.valor,
            reducao_base=self.reducao_base,
            desoneracao=_desoneracao(self.desoneracao),
        )


class IcmsSNIn(Estrito):
    grupo: Literal["ICMSSN"]

    def para_dominio(self) -> IcmsSN:
        return IcmsSN()


#: Choice do `TImpOS` (CT-e OS).
IcmsOSIn = Annotated[
    Icms00In | Icms20In | Icms45In | Icms90In | IcmsOutraUFIn | IcmsSNIn,
    Field(discriminator="grupo"),
]
#: Choice do `TImp` (CT-e 57): os do CT-e OS e o `ICMS60`.
IcmsIn = Annotated[
    Icms00In | Icms20In | Icms45In | Icms60In | Icms90In | IcmsOutraUFIn | IcmsSNIn,
    Field(discriminator="grupo"),
]


__all__ = [
    "UF",
    "UF_OU_EXTERIOR",
    "CodigoBeneficio",
    "ComponenteIn",
    "DesoneracaoIn",
    "Dinheiro",
    "DinheiroPositivo",
    "EnderecoIn",
    "Icms00In",
    "Icms20In",
    "Icms45In",
    "Icms60In",
    "Icms90In",
    "IcmsIn",
    "IcmsOSIn",
    "IcmsOutraUFIn",
    "IcmsSNIn",
    "LocalIn",
    "Municipio",
    "Percentual",
    "Quantidade",
    "Texto60",
]
