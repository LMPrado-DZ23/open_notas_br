"""Schema de entrada HTTP do CT-e OS (modelo 67).

Separado das dataclasses de domínio porque a borda precisa de erro de campo (422) antes do gerador: formatos e
tamanhos do XSD, dinheiro em `Decimal` com as casas do leiaute (nada de arredondar), datas **com fuso**.

**Não contém `tenant_id`**: o tenant vem da API key. Os valores fiscais (CFOP, CRT, ICMS, tributos federais)
são informados pelo chamador; a API não calcula tributo.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from app.cteos import MODELO, TipoServicoOS
from app.cteos.gerador import (
    Componente,
    DadosCTeOS,
    DocumentoReferenciado,
    Emitente,
    Endereco,
    Fretamento,
    Icms00,
    Icms20,
    Icms45,
    Icms90,
    IcmsOutraUF,
    IcmsSN,
    Local,
    ModalRodoviarioOS,
    Tomador,
    TributosFederais,
    Veiculo,
)
from notasbr.chave import ChaveAcesso
from notasbr.erros import ChaveInvalida

#: Siglas de `TUF_sem_EX` (emitente e endereços); `TUf` acrescenta `EX` (exterior).
UF = Literal[
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA", "PB",
    "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO",
]  # fmt: skip
UF_OU_EXTERIOR = UF | Literal["EX"]

#: `TDec_1302`: até 13 inteiros e 2 decimais.
Dinheiro = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=2)]
#: `TDec_0302`: até 3 inteiros e 2 decimais (alíquotas e percentuais de redução).
Percentual = Annotated[Decimal, Field(ge=0, max_digits=5, decimal_places=2)]
#: `TDec_1104`: até 11 inteiros e 4 decimais.
Quantidade = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=4)]
Texto60 = Annotated[str, Field(min_length=2, max_length=60)]
Municipio = Annotated[str, Field(pattern=r"^[0-9]{7}$")]


class EnderecoIn(BaseModel):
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


class EmitenteOSIn(BaseModel):
    #: CNPJ numérico: a chave de acesso deste projeto é composta só de dígitos.
    cnpj: str = Field(pattern=r"^\d{14}$")
    ie: str = Field(pattern=r"^[0-9]{2,14}$")
    nome: Texto60
    nome_fantasia: Texto60 | None = None
    crt: Literal["1", "2", "3", "4"]
    endereco: EnderecoIn
    fone: str | None = Field(default=None, pattern=r"^[0-9]{6,14}$")

    @property
    def uf(self) -> str:
        """UF do emitente: compõe o `cUF` da chave reservada pela numeração do projeto."""
        return self.endereco.uf

    def para_dominio(self) -> Emitente:
        return Emitente(
            cnpj=self.cnpj,
            ie=self.ie,
            nome=self.nome,
            nome_fantasia=self.nome_fantasia,
            crt=self.crt,
            endereco=self.endereco.para_dominio(),
            fone=self.fone,
        )


class TomadorIn(BaseModel):
    cnpj: str | None = Field(default=None, pattern=r"^\d{14}$")
    cpf: str | None = Field(default=None, pattern=r"^\d{11}$")
    ie: str | None = Field(default=None, pattern=r"^([0-9]{0,14}|ISENTO)$")
    nome: Texto60
    nome_fantasia: Texto60 | None = None
    fone: str | None = Field(default=None, pattern=r"^[0-9]{6,14}$")
    endereco: EnderecoIn
    email: str | None = Field(default=None, max_length=60, pattern=r"^[^@]+@[^\.]+\..+$")

    @model_validator(mode="after")
    def _um_documento(self) -> TomadorIn:
        if (self.cnpj is None) == (self.cpf is None):
            raise ValueError("tomador exige exatamente um documento: cnpj ou cpf")
        return self

    def para_dominio(self) -> Tomador:
        return Tomador(
            nome=self.nome,
            endereco=self.endereco.para_dominio(),
            cnpj=self.cnpj,
            cpf=self.cpf,
            ie=self.ie,
            nome_fantasia=self.nome_fantasia,
            fone=self.fone,
            email=self.email,
        )


class LocalIn(BaseModel):
    municipio_ibge: Municipio
    municipio: Texto60
    uf: UF_OU_EXTERIOR

    def para_dominio(self) -> Local:
        return Local(municipio_ibge=self.municipio_ibge, municipio=self.municipio, uf=self.uf)


class ComponenteIn(BaseModel):
    nome: str = Field(min_length=1, max_length=15)
    valor: Dinheiro

    def para_dominio(self) -> Componente:
        return Componente(nome=self.nome, valor=self.valor)


class Icms00In(BaseModel):
    grupo: Literal["ICMS00"]
    base: Dinheiro
    aliquota: Percentual
    valor: Dinheiro

    def para_dominio(self) -> Icms00:
        return Icms00(base=self.base, aliquota=self.aliquota, valor=self.valor)


class Icms20In(BaseModel):
    grupo: Literal["ICMS20"]
    reducao_base: Percentual
    base: Dinheiro
    aliquota: Percentual
    valor: Dinheiro

    def para_dominio(self) -> Icms20:
        return Icms20(
            reducao_base=self.reducao_base, base=self.base, aliquota=self.aliquota, valor=self.valor
        )


class Icms45In(BaseModel):
    grupo: Literal["ICMS45"]
    cst: Literal["40", "41", "51"]

    def para_dominio(self) -> Icms45:
        return Icms45(cst=self.cst)


class Icms90In(BaseModel):
    grupo: Literal["ICMS90"]
    reducao_base: Percentual | None = None
    base: Dinheiro
    aliquota: Percentual
    valor: Dinheiro
    credito: Dinheiro | None = None

    def para_dominio(self) -> Icms90:
        return Icms90(
            base=self.base,
            aliquota=self.aliquota,
            valor=self.valor,
            reducao_base=self.reducao_base,
            credito=self.credito,
        )


class IcmsOutraUFIn(BaseModel):
    grupo: Literal["ICMSOutraUF"]
    reducao_base: Percentual | None = None
    base: Dinheiro
    aliquota: Percentual
    valor: Dinheiro

    def para_dominio(self) -> IcmsOutraUF:
        return IcmsOutraUF(
            base=self.base, aliquota=self.aliquota, valor=self.valor, reducao_base=self.reducao_base
        )


class IcmsSNIn(BaseModel):
    grupo: Literal["ICMSSN"]

    def para_dominio(self) -> IcmsSN:
        return IcmsSN()


IcmsIn = Annotated[
    Icms00In | Icms20In | Icms45In | Icms90In | IcmsOutraUFIn | IcmsSNIn,
    Field(discriminator="grupo"),
]


class TributosFederaisIn(BaseModel):
    pis: Dinheiro | None = None
    cofins: Dinheiro | None = None
    ir: Dinheiro | None = None
    inss: Dinheiro | None = None
    csll: Dinheiro | None = None

    def para_dominio(self) -> TributosFederais:
        return TributosFederais(
            pis=self.pis, cofins=self.cofins, ir=self.ir, inss=self.inss, csll=self.csll
        )


class DocumentoReferenciadoIn(BaseModel):
    chave_bpe: str | None = Field(default=None, pattern=r"^[0-9]{44}$")
    numero: str | None = Field(default=None, min_length=1, max_length=20)
    serie: str | None = Field(default=None, min_length=1, max_length=3)
    subserie: str | None = Field(default=None, min_length=1, max_length=3)
    data_emissao: date | None = None
    valor: Dinheiro | None = None

    @model_validator(mode="after")
    def _um_tipo(self) -> DocumentoReferenciadoIn:
        nao_eletronico = (self.numero, self.serie, self.subserie, self.data_emissao, self.valor)
        if self.chave_bpe is not None:
            if any(campo is not None for campo in nao_eletronico):
                raise ValueError("documento referenciado com chave_bpe não leva dados de documento")
            return self
        if self.numero is None or self.data_emissao is None:
            raise ValueError("documento referenciado exige chave_bpe ou numero e data_emissao")
        return self

    def para_dominio(self) -> DocumentoReferenciado:
        return DocumentoReferenciado(
            chave_bpe=self.chave_bpe,
            numero=self.numero,
            serie=self.serie,
            subserie=self.subserie,
            data_emissao=self.data_emissao,
            valor=self.valor,
        )


class VeiculoIn(BaseModel):
    placa: str = Field(pattern=r"^([A-Z]{2,3}[0-9]{4}|[A-Z]{3,4}[0-9]{3}|[A-Z0-9]{7})$")
    renavam: str | None = Field(default=None, min_length=9, max_length=11)
    uf: UF_OU_EXTERIOR | None = None

    def para_dominio(self) -> Veiculo:
        return Veiculo(placa=self.placa, renavam=self.renavam, uf=self.uf)


class FretamentoIn(BaseModel):
    #: 1 = eventual, 2 = contínuo.
    tipo: Literal["1", "2"]
    dh_viagem: AwareDatetime | None = None

    def para_dominio(self) -> Fretamento:
        return Fretamento(tipo=self.tipo, dh_viagem=self.dh_viagem)


class ModalRodoviarioOSIn(BaseModel):
    taf: str | None = Field(default=None, pattern=r"^[0-9]{12}$")
    nro_reg_estadual: str | None = Field(default=None, pattern=r"^[0-9]{25}$")
    veiculo: VeiculoIn | None = None
    fretamento: FretamentoIn | None = None

    @model_validator(mode="after")
    def _um_registro(self) -> ModalRodoviarioOSIn:
        if (self.taf is None) == (self.nro_reg_estadual is None):
            raise ValueError("modal exige exatamente um: taf ou nro_reg_estadual")
        return self

    def para_dominio(self) -> ModalRodoviarioOS:
        return ModalRodoviarioOS(
            taf=self.taf,
            nro_reg_estadual=self.nro_reg_estadual,
            veiculo=self.veiculo.para_dominio() if self.veiculo else None,
            fretamento=self.fretamento.para_dominio() if self.fretamento else None,
        )


class CTeOSIn(BaseModel):
    #: Omitidos, o motor reserva a próxima sequência e compõe a chave localmente.
    numero: int | None = Field(default=None, ge=1, le=999_999_999)
    #: A numeração transacional do projeto exige série >= 1; 890-899 é faixa reservada (regra 670).
    serie: int = Field(ge=1, le=999)
    chave: str | None = Field(default=None, pattern=r"^[0-9]{44}$")
    tipo_servico: TipoServicoOS
    cfop: str = Field(pattern=r"^[123567][0-9]([0-9][1-9]|[1-9][0-9])$")
    natureza_operacao: str = Field(min_length=1, max_length=60)
    data_emissao: AwareDatetime
    #: 1 contribuinte ICMS, 2 contribuinte isento de inscrição, 9 não contribuinte.
    ind_ie_tomador: Literal["1", "2", "9"]
    formato_impressao: Literal["1", "2"] = "1"
    emitente: EmitenteOSIn
    tomador: TomadorIn | None = None
    inicio: LocalIn | None = None
    fim: LocalIn | None = None
    percurso: list[UF_OU_EXTERIOR] = Field(default_factory=list, max_length=25)
    valor_total: Dinheiro
    valor_receber: Dinheiro
    componentes: list[ComponenteIn] = Field(default_factory=list)
    icms: IcmsIn
    valor_total_tributos: Dinheiro | None = None
    informacoes_fisco: str | None = Field(default=None, min_length=1, max_length=2000)
    tributos_federais: TributosFederaisIn | None = None
    descricao_servico: str = Field(min_length=1, max_length=30)
    quantidade: Quantidade | None = None
    modal: ModalRodoviarioOSIn | None = None
    documentos_referenciados: list[DocumentoReferenciadoIn] = Field(default_factory=list)
    observacoes: str | None = Field(default=None, min_length=1, max_length=2000)

    @field_validator("chave")
    @classmethod
    def _chave_do_modelo(cls, valor: str | None) -> str | None:
        if valor is None:
            return None
        try:
            chave = ChaveAcesso.parse(valor)
        except ChaveInvalida as exc:
            raise ValueError("chave de acesso inválida: dígito verificador ou formato") from exc
        if chave.modelo != str(MODELO):
            raise ValueError("chave de acesso inválida: modelo diferente de 67")
        return valor

    def para_dominio(self, *, ambiente: str) -> DadosCTeOS:
        if self.numero is None or self.chave is None:
            raise ValueError("número e chave devem ser preenchidos antes de converter para domínio")
        return DadosCTeOS(
            numero=self.numero,
            serie=self.serie,
            chave=self.chave,
            ambiente=ambiente,
            tipo_servico=self.tipo_servico,
            cfop=self.cfop,
            natureza_operacao=self.natureza_operacao,
            data_emissao=self.data_emissao,
            ind_ie_tomador=self.ind_ie_tomador,
            formato_impressao=self.formato_impressao,
            emitente=self.emitente.para_dominio(),
            tomador=self.tomador.para_dominio() if self.tomador else None,
            inicio=self.inicio.para_dominio() if self.inicio else None,
            fim=self.fim.para_dominio() if self.fim else None,
            percurso=tuple(self.percurso),
            valor_total=self.valor_total,
            valor_receber=self.valor_receber,
            componentes=tuple(componente.para_dominio() for componente in self.componentes),
            icms=self.icms.para_dominio(),
            valor_total_tributos=self.valor_total_tributos,
            informacoes_fisco=self.informacoes_fisco,
            tributos_federais=(
                self.tributos_federais.para_dominio() if self.tributos_federais else None
            ),
            descricao_servico=self.descricao_servico,
            quantidade=self.quantidade,
            modal=self.modal.para_dominio() if self.modal else None,
            documentos_referenciados=tuple(
                documento.para_dominio() for documento in self.documentos_referenciados
            ),
            observacoes=self.observacoes,
        )


__all__ = [
    "CTeOSIn",
    "ComponenteIn",
    "DocumentoReferenciadoIn",
    "EmitenteOSIn",
    "EnderecoIn",
    "FretamentoIn",
    "LocalIn",
    "ModalRodoviarioOSIn",
    "TomadorIn",
    "TributosFederaisIn",
    "VeiculoIn",
]
