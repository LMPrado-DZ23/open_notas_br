"""Schema de entrada HTTP do CT-e (modelo 57).

Separado das dataclasses de domínio porque a borda precisa de erro de campo (422) antes do gerador: formatos e
tamanhos do XSD, dinheiro em `Decimal` com as casas do leiaute (nada de arredondar) e campo desconhecido recusado
(`extra="forbid"`), para que nada do pedido seja descartado em silêncio.

**Nenhum valor fiscal é presumido.** CFOP, natureza, tipo do CT-e e do serviço, modal, início e fim da prestação,
`retira`, indicador de IE do tomador, papéis, componentes, ICMS, IBS/CBS e carga vêm do chamador. Até a versão
anterior o pedido era reduzido (sem esses campos) e o gerador os fixava (CFOP 5353, ICMS00 a 12%, CRT 3, carga com o
valor do frete...); hoje o pedido reduzido recebe 422 com a lista do que informar (`MUDANCA_DO_CONTRATO`).

**Não contém `tenant_id`.** O tenant vem da API key (`app.api.deps.tenant_atual`); aceitá-lo no corpo permitiria
um cliente emitir no CNPJ de outro.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.identificadores import ChaveDeAcesso, Cnpj, CnpjNormalizado
from app.cte import PapelTomador, modais
from app.cte import ibscbs as reforma
from app.cte.comum import IcmsUFFim
from app.cte.gerador import (
    Carga,
    DadosCTe,
    DocumentoAnteriorPapel,
    DocumentoNFe,
    EmissorDocumentoAnterior,
    Emitente,
    Endereco,
    Observacao,
    OutroDocumento,
    Pessoa,
    QuantidadeCarga,
    Substituicao,
)
from app.cte.pedido_comum import (
    UF,
    UF_OU_EXTERIOR,
    ComponenteIn,
    Dinheiro,
    EnderecoIn,
    IcmsIn,
    LocalIn,
    Percentual,
    Quantidade,
    Texto60,
)
from notasbr.cadastros import (
    MENSAGEM_CNPJ_INVALIDO,
    apenas_digitos,
    forma_cnpj,
    forma_cnpj_ou_cpf,
)
from notasbr.chave import ChaveAcesso
from notasbr.erros import ChaveInvalida

#: CNPJ tem 14 dígitos; CPF, 11.
TAMANHO_CNPJ = 14
TAMANHO_CPF = 11

Chave = ChaveDeAcesso
#: `TDec_0302_04RTC`: alíquotas e percentuais do IBS/CBS, até 3 inteiros e 4 decimais.
PercentualRTC = Annotated[Decimal, Field(ge=0, max_digits=7, decimal_places=4)]
Texto = Annotated[str, Field(min_length=1)]

#: Campos que o pedido reduzido (contrato anterior) não trazia e o gerador presumia. Faltando qualquer um, o 422
#: lista todos de uma vez, com a explicação da mudança.
CAMPOS_FISCAIS = (
    "tipo_cte",
    "cfop",
    "natureza_operacao",
    "modal",
    "tipo_servico",
    "inicio",
    "fim",
    "retira",
    "ind_ie_tomador",
    "valor_receber",
    "icms",
)
#: Campos do contrato anterior que deixaram de existir, com o substituto.
CAMPOS_ANTIGOS = {
    "peso": "carga.quantidades (unidade, tipo_medida e quantidade: o motor não presume 'PESO BRUTO' em kg)",
    "produto": "carga.produto_predominante",
}
MUDANCA_DO_CONTRATO = (
    "o CT-e não tem mais valor fiscal presumido: antes o motor fixava CFOP 5353, natureza, ICMS00 a 12%, CRT 3, "
    "retira 1, indIEToma 1, início no município do emitente, valor da carga igual ao do frete, tpCTe 0 e tpServ 0. "
    "Informe-os no pedido (schema CTeIn do openapi.json; ADR-023)"
)


#: CT-e Simplificado: mesmo modelo 57, `tpCTe` 5 e 6 (NT CT-e 2024.002 v1.05), documento próprio.
TIPOS_SIMPLIFICADO = {
    tipo: (
        f"tipo_cte {tipo} é CT-e Simplificado (NT CT-e 2024.002 v1.05): documento próprio "
        "(cteSimp_v4.00.xsd, entregas em det): use POST /v1/transportes/cte-simplificado (gera) ou "
        "/v1/transportes/cte-simplificado/emitir (transmite)"
    )
    for tipo in ("5", "6")
}


class ArtigoPerigosoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    numero_onu: str = Field(
        pattern=r"^([0-9]{4}|ND)$", description="número ONU/UN (4 dígitos) ou ND"
    )
    volumes: str = Field(
        min_length=1, max_length=20, description="quantidade total de volumes com artigos perigosos"
    )
    quantidade: Decimal = Field(ge=0, max_digits=15, decimal_places=4)
    unidade: Literal["1", "2", "3", "4", "5"] = Field(
        description="1 KG, 2 KG G, 3 litros, 4 TI (radioativos), 5 unidades"
    )

    def dominio(self) -> modais.ArtigoPerigoso:
        return modais.ArtigoPerigoso(self.numero_onu, self.volumes, self.quantidade, self.unidade)


class AereoIn(BaseModel):
    """`infModal/aereo` (Anexo I, item 3.2)."""

    model_config = ConfigDict(extra="forbid")

    data_prevista: date = Field(description="dPrevAereo: data prevista da entrega")
    dimensao: str | None = Field(
        default=None, min_length=5, max_length=14, description="xDime, 1234X1234X1234 (cm)"
    )
    manuseio: list[Annotated[str, Field(pattern=r"^(0[1-9]|1[0-5]|99)$")]] = Field(
        default_factory=list, description="cInfManu: códigos de manuseio (D44)"
    )
    classe_tarifa: Literal["M", "G", "E"] = Field(description="M mínima, G geral, E específica")
    valor_tarifa: Dinheiro
    codigo_tarifa: str | None = Field(default=None, min_length=1, max_length=4)
    minuta: str | None = Field(default=None, pattern=r"^[0-9]{9}$")
    oca: str | None = Field(
        default=None, pattern=r"^[0-9]{11}$", description="número operacional do conhecimento aéreo"
    )
    perigosos: list[ArtigoPerigosoIn] = Field(default_factory=list)

    def dominio(self) -> modais.Aereo:
        return modais.Aereo(
            data_prevista=self.data_prevista,
            dimensao=self.dimensao,
            manuseio=tuple(self.manuseio),
            classe_tarifa=self.classe_tarifa,
            valor_tarifa=self.valor_tarifa,
            codigo_tarifa=self.codigo_tarifa,
            minuta=self.minuta,
            oca=self.oca,
            perigosos=tuple(item.dominio() for item in self.perigosos),
        )


Rateada = Annotated[Decimal, Field(ge=0, max_digits=6, decimal_places=3)]


class NotaDoContainerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    serie: str = Field(min_length=1, max_length=3)
    numero: str = Field(min_length=1, max_length=20)
    unidade_rateada: Rateada | None = None


class NFeDoContainerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chave: Chave
    unidade_rateada: Rateada | None = None


class ContainerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    numero: str = Field(min_length=1, max_length=20)
    lacres: list[Annotated[str, Field(min_length=1, max_length=20)]] = Field(
        default_factory=list, max_length=3
    )
    notas: list[NotaDoContainerIn] = Field(default_factory=list)
    nfes: list[NFeDoContainerIn] = Field(default_factory=list)

    def dominio(self) -> modais.Container:
        return modais.Container(
            numero=self.numero,
            lacres=tuple(self.lacres),
            notas=tuple(
                modais.NotaDoContainer(n.serie, n.numero, n.unidade_rateada) for n in self.notas
            ),
            nfes=tuple(modais.NFeDoContainer(n.chave, n.unidade_rateada) for n in self.nfes),
        )


class AquaviarioIn(BaseModel):
    """`infModal/aquav` (Anexo I, item 3.4)."""

    model_config = ConfigDict(extra="forbid")

    valor_prestacao: Dinheiro = Field(description="vPrest: base de cálculo do AFRMM")
    afrmm: Dinheiro = Field(description="vAFRMM")
    navio: str = Field(min_length=1, max_length=60)
    direcao: Literal["N", "S", "L", "O"]
    irin: str = Field(min_length=1, max_length=10, description="Irin do navio")
    balsas: list[Annotated[str, Field(min_length=1, max_length=60)]] = Field(
        default_factory=list, max_length=3
    )
    viagem: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,9}$")
    containers: list[ContainerIn] = Field(
        default_factory=list,
        description="só para redespacho intermediário e serviço vinculado a multimodal (526)",
    )
    tipo_navegacao: Literal["0", "1"] | None = Field(
        default=None, description="0 interior, 1 cabotagem"
    )

    def dominio(self) -> modais.Aquaviario:
        return modais.Aquaviario(
            valor_prestacao=self.valor_prestacao,
            afrmm=self.afrmm,
            navio=self.navio,
            direcao=self.direcao,
            irin=self.irin,
            balsas=tuple(self.balsas),
            viagem=self.viagem,
            containers=tuple(item.dominio() for item in self.containers),
            tipo_navegacao=self.tipo_navegacao,
        )


class EnderecoFerroviaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    logradouro: str = Field(min_length=2, max_length=255)
    municipio_ibge: str = Field(pattern=r"^[0-9]{7}$")
    municipio: str = Field(min_length=2, max_length=60)
    cep: str = Field(pattern=r"^[0-9]{8}$")
    uf: str = Field(pattern=r"^[A-Z]{2}$")
    numero: str | None = Field(default=None, min_length=1, max_length=60)
    complemento: str | None = Field(default=None, min_length=1, max_length=60)
    bairro: str | None = Field(default=None, min_length=2, max_length=60)


class FerroviaEnvolvidaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cnpj: Cnpj
    nome: str = Field(min_length=2, max_length=60)
    endereco: EnderecoFerroviaIn
    codigo_interno: str | None = Field(default=None, min_length=1, max_length=10)
    ie: str | None = Field(default=None, min_length=2, max_length=14)


class TrafegoMutuoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    responsavel_faturamento: Literal["1", "2"] = Field(
        description="1 ferrovia de origem, 2 de destino"
    )
    ferrovia_emitente: Literal["1", "2"] = Field(description="1 ferrovia de origem, 2 de destino")
    valor_frete: Dinheiro
    chave_cte_origem: Chave | None = None
    ferrovias: list[FerroviaEnvolvidaIn] = Field(default_factory=list)


class FerroviarioIn(BaseModel):
    """`infModal/ferrov` (Anexo I, item 3.3)."""

    model_config = ConfigDict(extra="forbid")

    tipo_trafego: Literal["0", "1", "2", "3"] = Field(
        description="0 próprio, 1 mútuo (exige trafego_mutuo, 582), 2 rodoferroviário, 3 rodoviário"
    )
    fluxo: str = Field(min_length=1, max_length=10)
    trafego_mutuo: TrafegoMutuoIn | None = None

    def dominio(self) -> modais.Ferroviario:
        mutuo = self.trafego_mutuo
        return modais.Ferroviario(
            tipo_trafego=self.tipo_trafego,
            fluxo=self.fluxo,
            trafego_mutuo=None
            if mutuo is None
            else modais.TrafegoMutuo(
                responsavel_faturamento=mutuo.responsavel_faturamento,
                ferrovia_emitente=mutuo.ferrovia_emitente,
                valor_frete=mutuo.valor_frete,
                chave_cte_origem=mutuo.chave_cte_origem,
                ferrovias=tuple(
                    modais.FerroviaEnvolvida(
                        cnpj=f.cnpj,
                        nome=f.nome,
                        codigo_interno=f.codigo_interno,
                        ie=f.ie,
                        endereco=modais.EnderecoFerrovia(
                            logradouro=f.endereco.logradouro,
                            municipio_ibge=f.endereco.municipio_ibge,
                            municipio=f.endereco.municipio,
                            cep=f.endereco.cep,
                            uf=f.endereco.uf,
                            numero=f.endereco.numero,
                            complemento=f.endereco.complemento,
                            bairro=f.endereco.bairro,
                        ),
                    )
                    for f in mutuo.ferrovias
                ),
            ),
        )


class DutoviarioIn(BaseModel):
    """`infModal/duto` (Anexo I, item 3.5)."""

    model_config = ConfigDict(extra="forbid")

    data_inicio: date
    data_fim: date
    valor_tarifa: Decimal | None = Field(default=None, ge=0, max_digits=15, decimal_places=6)
    data_referencia_pagamento: date | None = None
    classificacao: Literal["1", "2", "3"] | None = None
    tipo_contratacao: Literal["0", "1", "2"] | None = None
    ponto_entrada: str | None = Field(default=None, min_length=2, max_length=20)
    ponto_saida: str | None = Field(default=None, min_length=2, max_length=20)
    contrato: str | None = Field(default=None, min_length=2, max_length=20)

    def dominio(self) -> modais.Dutoviario:
        return modais.Dutoviario(
            data_inicio=self.data_inicio,
            data_fim=self.data_fim,
            valor_tarifa=self.valor_tarifa,
            data_referencia_pagamento=self.data_referencia_pagamento,
            classificacao=self.classificacao,
            tipo_contratacao=self.tipo_contratacao,
            ponto_entrada=self.ponto_entrada,
            ponto_saida=self.ponto_saida,
            contrato=self.contrato,
        )


class SeguroMultimodalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seguradora: str = Field(min_length=1, max_length=30)
    cnpj_seguradora: Cnpj | None = Field(
        default=None,
        description=(
            "CNPJ da seguradora. O Anexo I (item 3.6) o torna obrigatório só quando o responsável pelo seguro "
            "é o responsável pela contratação do transporte (pessoa jurídica). Este pedido não informa quem é "
            "o responsável pelo seguro, então a obrigatoriedade NÃO é conferida aqui: sem o campo, o XML sai "
            "com `CNPJ` vazio (o XSD aceita) e o autorizador decide. Informe-o sempre que o seguro for do "
            "responsável pela contratação"
        ),
    )
    apolice: str = Field(min_length=1, max_length=20)
    averbacao: str = Field(min_length=1, max_length=20)


class MultimodalIn(BaseModel):
    """`infModal/multimodal` (Anexo I, item 3.6)."""

    model_config = ConfigDict(extra="forbid")

    cotm: str = Field(
        min_length=1,
        max_length=20,
        description="número do Certificado do Operador de Transporte Multimodal",
    )
    negociavel: bool
    seguro: SeguroMultimodalIn | None = None

    def dominio(self) -> modais.Multimodal:
        seguro = self.seguro
        return modais.Multimodal(
            cotm=self.cotm,
            negociavel=self.negociavel,
            seguro=None
            if seguro is None
            else modais.Seguro(
                seguradora=seguro.seguradora,
                cnpj_seguradora=seguro.cnpj_seguradora,
                apolice=seguro.apolice,
                averbacao=seguro.averbacao,
            ),
        )


class SubstituicaoIn(BaseModel):
    """`infCteSub`: chave do CT-e substituído; `altera_tomador` marca a substituição para trocar o tomador."""

    model_config = ConfigDict(extra="forbid")

    chave: Chave
    altera_tomador: bool = False

    def para_dominio(self) -> Substituicao:
        return Substituicao(chave=self.chave, altera_tomador=self.altera_tomador)


class EnderecoPessoaIn(EnderecoIn):
    """`TEndereco`: o do emitente (`EnderecoIn`) mais a UF `EX` e o país, para pessoa no exterior."""

    uf: UF_OU_EXTERIOR  # type: ignore[assignment]  # TEndereco usa TUf (com EX); TEndeEmi, TUF_sem_EX
    codigo_pais: str | None = Field(default=None, pattern=r"^[0-9]{1,4}$")
    pais: str | None = Field(default=None, min_length=1, max_length=60)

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
            codigo_pais=self.codigo_pais,
            pais=self.pais,
        )


class EmitenteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: CNPJ numérico ou alfanumérico (`TCnpj`, NT 2025.001 §4).
    cnpj: Cnpj
    ie: str = Field(pattern=r"^[0-9]{2,14}$")
    ie_st: str | None = Field(default=None, pattern=r"^[0-9]{2,14}$")
    nome: Texto60
    nome_fantasia: Texto60 | None = None
    #: Código do Regime Tributário: 1 Simples Nacional, 2 SN excesso de sublimite, 3 normal, 4 MEI.
    crt: Literal["1", "2", "3", "4"]
    #: `tpRegimeIBSCBS` (NT 2026.005).
    regime_ibscbs: Literal["1", "2", "3", "4"] | None = None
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
            crt=self.crt,
            endereco=self.endereco.para_dominio(),
            nome_fantasia=self.nome_fantasia,
            fone=self.fone,
            ie_st=self.ie_st,
            regime_ibscbs=self.regime_ibscbs,
        )


class PessoaIn(BaseModel):
    """Remetente, expedidor, recebedor, destinatário ou tomador `toma4`."""

    model_config = ConfigDict(extra="forbid")

    nome: Texto60
    #: CNPJ (alfanumérico aceito); máscara e minúscula viram a forma canônica.
    cnpj: CnpjNormalizado | None = Field(
        default=None, min_length=TAMANHO_CNPJ, max_length=TAMANHO_CNPJ
    )
    cpf: str | None = Field(default=None, min_length=TAMANHO_CPF, max_length=TAMANHO_CPF)
    ie: str | None = Field(default=None, pattern=r"^([0-9]{0,14}|ISENTO)$")
    nome_fantasia: Texto60 | None = None
    fone: str | None = Field(default=None, pattern=r"^[0-9]{6,14}$")
    email: str | None = Field(default=None, max_length=60, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
    inscricao_suframa: str | None = Field(default=None, pattern=r"^[0-9]{8,9}$")
    endereco: EnderecoPessoaIn

    @field_validator("cnpj")
    @classmethod
    def _cnpj_na_forma(cls, valor: str | None) -> str | None:
        if valor is not None and not forma_cnpj(valor):
            raise ValueError(MENSAGEM_CNPJ_INVALIDO)
        return valor

    @field_validator("cpf")
    @classmethod
    def _cpf_so_digitos(cls, valor: str | None) -> str | None:
        if valor is not None and apenas_digitos(valor) != valor:
            raise ValueError("CPF deve conter apenas dígitos")
        return valor

    @model_validator(mode="after")
    def _um_documento(self) -> PessoaIn:
        if (self.cnpj is None) == (self.cpf is None):
            raise ValueError("pessoa exige exatamente um documento: cnpj ou cpf")
        return self

    def para_dominio(self) -> Pessoa:
        return Pessoa(
            nome=self.nome,
            endereco=self.endereco.para_dominio(),
            cnpj=self.cnpj,
            cpf=self.cpf,
            ie=self.ie,
            nome_fantasia=self.nome_fantasia,
            fone=self.fone,
            email=self.email,
            inscricao_suframa=self.inscricao_suframa,
        )


class QuantidadeCargaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: `cUnid`: 00 M3, 01 KG, 02 TON, 03 UNIDADE, 04 LITROS, 05 MMBTU.
    unidade: Literal["00", "01", "02", "03", "04", "05"]
    tipo_medida: str = Field(min_length=1, max_length=20)
    quantidade: Quantidade

    def para_dominio(self) -> QuantidadeCarga:
        return QuantidadeCarga(
            unidade=self.unidade, tipo_medida=self.tipo_medida, quantidade=self.quantidade
        )


class CargaIn(BaseModel):
    """`infCarga`: o valor da carga é próprio (o das mercadorias), nunca o do frete."""

    model_config = ConfigDict(extra="forbid")

    valor: Dinheiro | None = None
    produto_predominante: str = Field(min_length=1, max_length=60)
    outras_caracteristicas: str | None = Field(default=None, min_length=1, max_length=30)
    quantidades: list[QuantidadeCargaIn] = Field(min_length=1)
    #: `vCargaAverb`: valor da carga para averbação do seguro (o leiaute 4.00 não tem grupo de seguro).
    valor_averbacao: Dinheiro | None = None

    def para_dominio(self) -> Carga:
        return Carga(
            produto_predominante=self.produto_predominante,
            quantidades=tuple(q.para_dominio() for q in self.quantidades),
            valor=self.valor,
            outras_caracteristicas=self.outras_caracteristicas,
            valor_averbacao=self.valor_averbacao,
        )


class DocumentoNFeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chave: Chave
    pin_suframa: str | None = Field(default=None, pattern=r"^[1-9][0-9]{1,8}$")
    data_prevista: date | None = None

    def para_dominio(self) -> DocumentoNFe:
        return DocumentoNFe(
            chave=self.chave, pin_suframa=self.pin_suframa, data_prevista=self.data_prevista
        )


class OutroDocumentoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: 00 declaração, 10 dutoviário, 59 CF-e SAT, 65 NFC-e, 99 outros.
    tipo: Literal["00", "10", "59", "65", "99"]
    descricao: str | None = Field(default=None, min_length=1, max_length=100)
    numero: str | None = Field(default=None, min_length=1, max_length=20)
    data_emissao: date | None = None
    valor: Dinheiro | None = None
    data_prevista: date | None = None

    def para_dominio(self) -> OutroDocumento:
        return OutroDocumento(
            tipo=self.tipo,
            descricao=self.descricao,
            numero=self.numero,
            data_emissao=self.data_emissao,
            valor=self.valor,
            data_prevista=self.data_prevista,
        )


class DocumentoAnteriorPapelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: `TDocAssoc`: 07 ATRE, 08 DTA, 09 conhecimento aéreo internacional, 10 conhecimento - carta de porte
    #: internacional, 11 conhecimento avulso, 12 TIF, 13 BL.
    tipo: Literal["07", "08", "09", "10", "11", "12", "13"]
    serie: str = Field(min_length=1, max_length=3)
    subserie: str | None = Field(default=None, min_length=1, max_length=2)
    numero: str = Field(min_length=1, max_length=30)
    data_emissao: date

    def para_dominio(self) -> DocumentoAnteriorPapel:
        return DocumentoAnteriorPapel(
            tipo=self.tipo,
            serie=self.serie,
            subserie=self.subserie,
            numero=self.numero,
            data_emissao=self.data_emissao,
        )


class EmissorDocumentoAnteriorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cnpj: Cnpj | None = None
    cpf: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    ie: str = Field(pattern=r"^[0-9]{2,14}$")
    uf: UF_OU_EXTERIOR
    nome: Texto60
    chaves_cte: list[Chave] = Field(default_factory=list)
    papeis: list[DocumentoAnteriorPapelIn] = Field(default_factory=list)

    def para_dominio(self) -> EmissorDocumentoAnterior:
        return EmissorDocumentoAnterior(
            nome=self.nome,
            ie=self.ie,
            uf=self.uf,
            cnpj=self.cnpj,
            cpf=self.cpf,
            chaves_cte=tuple(self.chaves_cte),
            papeis=tuple(p.para_dominio() for p in self.papeis),
        )


class ObservacaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    campo: str = Field(min_length=1, max_length=20)
    texto: str = Field(min_length=1, max_length=160)

    def para_dominio(self) -> Observacao:
        return Observacao(campo=self.campo, texto=self.texto)


class IcmsUFFimIn(BaseModel):
    """Partilha do ICMS com a UF de término (DIFAL da prestação a não contribuinte), valores do chamador."""

    model_config = ConfigDict(extra="forbid")

    base: Dinheiro
    percentual_fcp: Percentual
    aliquota_interna: Percentual
    aliquota_interestadual: Percentual
    valor_fcp: Dinheiro
    valor_uf_fim: Dinheiro
    valor_uf_inicio: Dinheiro

    def para_dominio(self) -> IcmsUFFim:
        return IcmsUFFim(
            base=self.base,
            percentual_fcp=self.percentual_fcp,
            aliquota_interna=self.aliquota_interna,
            aliquota_interestadual=self.aliquota_interestadual,
            valor_fcp=self.valor_fcp,
            valor_uf_fim=self.valor_uf_fim,
            valor_uf_inicio=self.valor_uf_inicio,
        )


class ParcelaIn(BaseModel):
    """`gIBSUF`, `gIBSMun` ou `gCBS`."""

    model_config = ConfigDict(extra="forbid")

    aliquota: PercentualRTC
    valor: Dinheiro
    percentual_diferimento: PercentualRTC | None = None
    valor_diferimento: Dinheiro | None = None
    valor_devolvido: Dinheiro | None = None
    percentual_devolvido: PercentualRTC | None = None
    percentual_reducao: PercentualRTC | None = None
    aliquota_efetiva: PercentualRTC | None = None

    @model_validator(mode="after")
    def _pares(self) -> ParcelaIn:
        for nomes in (
            ("percentual_diferimento", "valor_diferimento"),
            ("percentual_reducao", "aliquota_efetiva"),
        ):
            if (getattr(self, nomes[0]) is None) != (getattr(self, nomes[1]) is None):
                raise ValueError(f"{nomes[0]} e {nomes[1]} vão juntos (mesmo grupo do XSD)")
        if self.percentual_devolvido is not None and self.valor_devolvido is None:
            raise ValueError("percentual_devolvido exige valor_devolvido (gDevTrib)")
        return self

    def para_dominio(self) -> reforma.Parcela:
        return reforma.Parcela(
            aliquota=self.aliquota,
            valor=self.valor,
            diferimento=(
                reforma.Diferimento(self.percentual_diferimento, self.valor_diferimento)
                if self.percentual_diferimento is not None and self.valor_diferimento is not None
                else None
            ),
            devolucao=(
                reforma.Devolucao(self.valor_devolvido, self.percentual_devolvido)
                if self.valor_devolvido is not None
                else None
            ),
            reducao=(
                reforma.ReducaoAliquota(self.percentual_reducao, self.aliquota_efetiva)
                if self.percentual_reducao is not None and self.aliquota_efetiva is not None
                else None
            ),
        )


class TributacaoRegularIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cst: str = Field(pattern=r"^[0-9]{3}$")
    c_class_trib: str = Field(pattern=r"^[0-9]{6}$")
    aliquota_ibs_uf: PercentualRTC
    valor_ibs_uf: Dinheiro
    aliquota_ibs_mun: PercentualRTC
    valor_ibs_mun: Dinheiro
    aliquota_cbs: PercentualRTC
    valor_cbs: Dinheiro

    def para_dominio(self) -> reforma.TributacaoRegular:
        return reforma.TributacaoRegular(**self.model_dump())


class ValoresIbsCbsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base: Dinheiro
    ibs_uf: ParcelaIn
    ibs_mun: ParcelaIn
    valor_ibs: Dinheiro
    cbs: ParcelaIn
    tributacao_regular: TributacaoRegularIn | None = None

    def para_dominio(self) -> reforma.ValoresIbsCbs:
        return reforma.ValoresIbsCbs(
            base=self.base,
            ibs_uf=self.ibs_uf.para_dominio(),
            ibs_mun=self.ibs_mun.para_dominio(),
            valor_ibs=self.valor_ibs,
            cbs=self.cbs.para_dominio(),
            tributacao_regular=(
                self.tributacao_regular.para_dominio() if self.tributacao_regular else None
            ),
        )


class SimplesNacionalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aliquota_ibs: PercentualRTC | None = None
    valor_ibs: Dinheiro | None = None
    aliquota_cbs: PercentualRTC | None = None
    valor_cbs: Dinheiro | None = None

    @model_validator(mode="after")
    def _pares(self) -> SimplesNacionalIn:
        for tributo in ("ibs", "cbs"):
            if (getattr(self, f"aliquota_{tributo}") is None) != (
                getattr(self, f"valor_{tributo}") is None
            ):
                raise ValueError(
                    f"aliquota_{tributo} e valor_{tributo} vão juntos (g{tributo.upper()}SN)"
                )
        return self

    def para_dominio(self) -> reforma.SimplesNacional:
        return reforma.SimplesNacional(**self.model_dump())


class EstornoCreditoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valor_ibs: Dinheiro
    valor_cbs: Dinheiro

    def para_dominio(self) -> reforma.EstornoCredito:
        return reforma.EstornoCredito(valor_ibs=self.valor_ibs, valor_cbs=self.valor_cbs)


class IbsCbsIn(BaseModel):
    """`imp/IBSCBS` (NT CT-e 2025.001): CST e `cClassTrib` são decisão fiscal do chamador (tabela da RT 2025.002)."""

    model_config = ConfigDict(extra="forbid")

    cst: str = Field(pattern=r"^[0-9]{3}$")
    c_class_trib: str = Field(pattern=r"^[0-9]{6}$")
    doacao: bool = False
    valores: ValoresIbsCbsIn | None = None
    simples_nacional: SimplesNacionalIn | None = None
    estorno_credito: EstornoCreditoIn | None = None

    def para_dominio(self) -> reforma.IbsCbs:
        return reforma.IbsCbs(
            cst=self.cst,
            c_class_trib=self.c_class_trib,
            doacao=self.doacao,
            valores=self.valores.para_dominio() if self.valores else None,
            simples=self.simples_nacional.para_dominio() if self.simples_nacional else None,
            estorno=self.estorno_credito.para_dominio() if self.estorno_credito else None,
        )


class CTeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Omitidos, o motor reserva a próxima sequência e compõe a chave localmente.
    numero: int | None = Field(default=None, ge=1, le=999_999_999)
    serie: int = Field(ge=0, le=999)
    chave: ChaveDeAcesso | None = None
    #: 0 normal, 1 complementar (`chaves_complementadas`), 3 substituição (`substituicao`).
    tipo_cte: Literal["0", "1", "3"]
    cfop: str = Field(pattern=r"^[123567][0-9]([0-9][1-9]|[1-9][0-9])$")
    natureza_operacao: str = Field(min_length=1, max_length=60)
    data_emissao: datetime
    formato_impressao: Literal["1", "2"] = "1"
    #: 01 rodoviário (`rntrc`), 02 aéreo (`aereo`), 03 aquaviário (`aquaviario`), 04 ferroviário
    #: (`ferroviario`), 05 dutoviário (`dutoviario`) e 06 multimodal (`multimodal`): cada um com o seu grupo.
    modal: Literal["01", "02", "03", "04", "05", "06"]
    #: 0 normal, 1 subcontratação, 2 redespacho, 3 redespacho intermediário, 4 vinculado a multimodal.
    tipo_servico: Literal["0", "1", "2", "3", "4"]
    inicio: LocalIn
    fim: LocalIn
    #: O recebedor retira no aeroporto, filial, porto ou estação de destino? 0 sim, 1 não.
    retira: Literal["0", "1"]
    detalhe_retira: str | None = Field(default=None, min_length=1, max_length=160)
    #: 1 contribuinte ICMS, 2 contribuinte isento de inscrição, 9 não contribuinte.
    ind_ie_tomador: Literal["1", "2", "9"]
    papel_tomador: PapelTomador
    emitente: EmitenteIn
    remetente: PessoaIn | None = None
    expedidor: PessoaIn | None = None
    recebedor: PessoaIn | None = None
    destinatario: PessoaIn | None = None
    tomador: PessoaIn | None = None
    valor_total: Dinheiro = Field(gt=0)
    valor_liquido: Dinheiro | None = None
    valor_receber: Dinheiro
    componentes: list[ComponenteIn] = Field(default_factory=list)
    icms: IcmsIn
    icms_uf_fim: IcmsUFFimIn | None = None
    ibscbs: IbsCbsIn | None = None
    valor_total_tributos: Dinheiro | None = None
    informacoes_fisco: str | None = Field(default=None, min_length=1, max_length=2000)
    valor_total_dfe: Dinheiro | None = None
    #: Obrigatória no normal e na substituição; o complementar não leva carga.
    carga: CargaIn | None = None
    rntrc: str | None = Field(default=None, min_length=8, max_length=8, pattern=r"^[0-9]{8}$")
    aereo: AereoIn | None = None
    aquaviario: AquaviarioIn | None = None
    ferroviario: FerroviarioIn | None = None
    dutoviario: DutoviarioIn | None = None
    multimodal: MultimodalIn | None = None
    #: Chaves das NF-e transportadas (forma curta de `documentos_nfe`).
    chaves_documentos: list[Chave] = Field(default_factory=list)
    documentos_nfe: list[DocumentoNFeIn] = Field(default_factory=list)
    outros_documentos: list[OutroDocumentoIn] = Field(default_factory=list)
    chaves_dce: list[Chave] = Field(default_factory=list)
    documentos_anteriores: list[EmissorDocumentoAnteriorIn] = Field(default_factory=list)
    chaves_multimodal: list[Chave] = Field(default_factory=list)
    caracteristica_transporte: str | None = Field(default=None, min_length=1, max_length=15)
    caracteristica_servico: str | None = Field(default=None, min_length=1, max_length=30)
    funcionario_emissor: str | None = Field(default=None, min_length=1, max_length=20)
    origem_calculo: str | None = Field(default=None, min_length=2, max_length=40)
    destino_calculo: str | None = Field(default=None, min_length=2, max_length=40)
    observacoes: str | None = Field(default=None, min_length=1, max_length=2000)
    observacoes_contribuinte: list[ObservacaoIn] = Field(default_factory=list, max_length=10)
    observacoes_fisco: list[ObservacaoIn] = Field(default_factory=list, max_length=10)
    autorizados_xml: list[str] = Field(default_factory=list, max_length=10)
    versao_processo: str | None = Field(
        default=None,
        min_length=1,
        max_length=20,
        description="verProc: versão do aplicativo que emite; sem valor, a deste serviço",
    )
    chaves_complementadas: list[Chave] = Field(default_factory=list, max_length=10)
    substituicao: SubstituicaoIn | None = None

    @model_validator(mode="before")
    @classmethod
    def _sem_valor_presumido(cls, dados: Any) -> Any:
        """Pedido no formato anterior (reduzido) recebe um erro só, com tudo o que falta informar."""
        if not isinstance(dados, dict):
            return dados
        # Só texto serve de chave: lista ou objeto no JSON não é hasheável e o `in` do dicionário daria
        # TypeError (500). Valor de outro tipo segue para o Pydantic, que o recusa com 422.
        tipo = dados.get("tipo_cte")
        if isinstance(tipo, str) and tipo in TIPOS_SIMPLIFICADO:
            raise ValueError(TIPOS_SIMPLIFICADO[tipo])
        antigos = [
            f"{campo} (use {novo})" for campo, novo in CAMPOS_ANTIGOS.items() if campo in dados
        ]
        faltam = [campo for campo in CAMPOS_FISCAIS if campo not in dados]
        if antigos or faltam:
            partes = []
            if faltam:
                partes.append(f"informe {', '.join(faltam)}")
            if antigos:
                partes.append(f"campos que deixaram de existir: {'; '.join(antigos)}")
            raise ValueError(f"{MUDANCA_DO_CONTRATO}: {'; '.join(partes)}")
        return dados

    @field_validator("chave")
    @classmethod
    def _chave_do_modelo(cls, valor: str | None) -> str | None:
        if valor is None:
            return None
        try:
            chave = ChaveAcesso.parse(valor)
        except ChaveInvalida as exc:
            raise ValueError("chave de acesso inválida: dígito verificador ou formato") from exc
        if chave.modelo != "57":
            raise ValueError("chave de acesso inválida: modelo diferente de 57")
        return valor

    @field_validator("autorizados_xml")
    @classmethod
    def _autorizados(cls, valores: list[str]) -> list[str]:
        for valor in valores:
            if not forma_cnpj_ou_cpf(valor):
                raise ValueError(
                    "autorizado ao XML é CNPJ (14 posições, letras aceitas) ou CPF (11 dígitos)"
                )
        return valores

    @model_validator(mode="after")
    def _um_grupo_de_modal(self) -> CTeIn:
        self._modal_dados()
        return self

    def _modal_dados(self) -> modais.Modal | None:
        """Grupo do modal do pedido; mais de um, ou um que não é o do `modal`, é erro do pedido."""
        grupos = {
            "02": self.aereo,
            "03": self.aquaviario,
            "04": self.ferroviario,
            "05": self.dutoviario,
            "06": self.multimodal,
        }
        informados = [codigo for codigo, grupo in grupos.items() if grupo is not None]
        if informados and informados != [self.modal]:
            raise ValueError(
                f"modal {self.modal}: informe só o grupo do próprio modal (recebido o do modal "
                f"{', '.join(informados)})"
            )
        grupo = grupos.get(self.modal)
        return None if grupo is None else grupo.dominio()

    def para_dominio(self, *, ambiente: str) -> DadosCTe:
        """Converte para o domínio. `ambiente` é o `tpAmb` ("1"/"2") escolhido pela rota, nunca o corpo."""
        if self.numero is None or self.chave is None:
            raise ValueError("número e chave devem ser preenchidos antes de converter para domínio")

        def pessoa(modelo: PessoaIn | None) -> Pessoa | None:
            return modelo.para_dominio() if modelo else None

        return DadosCTe(
            numero=self.numero,
            serie=self.serie,
            chave=self.chave,
            ambiente=ambiente,
            tipo_cte=self.tipo_cte,
            cfop=self.cfop,
            natureza_operacao=self.natureza_operacao,
            data_emissao=self.data_emissao,
            formato_impressao=self.formato_impressao,
            modal=self.modal,
            tipo_servico=self.tipo_servico,
            inicio=self.inicio.para_dominio(),
            fim=self.fim.para_dominio(),
            retira=self.retira,
            detalhe_retira=self.detalhe_retira,
            ind_ie_tomador=self.ind_ie_tomador,
            papel_tomador=self.papel_tomador,
            emitente=self.emitente.para_dominio(),
            remetente=pessoa(self.remetente),
            expedidor=pessoa(self.expedidor),
            recebedor=pessoa(self.recebedor),
            destinatario=pessoa(self.destinatario),
            tomador=pessoa(self.tomador),
            valor_total=self.valor_total,
            valor_liquido=self.valor_liquido,
            valor_receber=self.valor_receber,
            componentes=tuple(c.para_dominio() for c in self.componentes),
            icms=self.icms.para_dominio(),
            icms_uf_fim=self.icms_uf_fim.para_dominio() if self.icms_uf_fim else None,
            ibscbs=self.ibscbs.para_dominio() if self.ibscbs else None,
            valor_total_tributos=self.valor_total_tributos,
            informacoes_fisco=self.informacoes_fisco,
            valor_total_dfe=self.valor_total_dfe,
            carga=self.carga.para_dominio() if self.carga else None,
            rntrc=self.rntrc,
            modal_dados=self._modal_dados(),
            chaves_documentos=tuple(self.chaves_documentos),
            documentos_nfe=tuple(d.para_dominio() for d in self.documentos_nfe),
            outros_documentos=tuple(d.para_dominio() for d in self.outros_documentos),
            chaves_dce=tuple(self.chaves_dce),
            documentos_anteriores=tuple(d.para_dominio() for d in self.documentos_anteriores),
            chaves_multimodal=tuple(self.chaves_multimodal),
            caracteristica_transporte=self.caracteristica_transporte,
            caracteristica_servico=self.caracteristica_servico,
            funcionario_emissor=self.funcionario_emissor,
            origem_calculo=self.origem_calculo,
            destino_calculo=self.destino_calculo,
            observacoes=self.observacoes,
            observacoes_contribuinte=tuple(o.para_dominio() for o in self.observacoes_contribuinte),
            observacoes_fisco=tuple(o.para_dominio() for o in self.observacoes_fisco),
            autorizados_xml=tuple(self.autorizados_xml),
            versao_processo=self.versao_processo,
            chaves_complementadas=tuple(self.chaves_complementadas),
            substituicao=self.substituicao.para_dominio() if self.substituicao else None,
        )


__all__ = [
    "CAMPOS_FISCAIS",
    "MUDANCA_DO_CONTRATO",
    "UF",
    "CTeIn",
    "CargaIn",
    "EmitenteIn",
    "EnderecoPessoaIn",
    "IbsCbsIn",
    "PessoaIn",
]
