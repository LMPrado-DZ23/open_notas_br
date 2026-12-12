"""Schema de entrada HTTP para geração de MDF-e.

Passo 1 de 5 da exposição na API (auditoria §25). Sem `tenant_id` no corpo: o tenant vem da
API key.

`modal_rodoviario` é **obrigatório** (mudança não aditiva do contrato): o `mdfeModalRodoviario_v3.00.xsd` exige o
veículo de tração com placa, tara, de 1 a 10 condutores, tipo de rodado e tipo de carroceria, e sem isso o
autorizador recusa o MDF-e. Aqui ficam os formatos, tamanhos, enumerações, escolhas e cardinalidades do XSD do modal
(422 de validação, com o campo em `detail`); as regras do MOC que cruzam campos (CPF e CNPJ com dígito, condutor
repetido, somas do pagamento, placa nacional, RNTRC na operação interestadual) ficam em `app.mdfe.rodoviario` e
recusam com `REGRA_LEIAUTE`. O que sobra (por exemplo, espaço nas pontas de um nome ou caractere fora do conjunto
do leiaute) é recusado pelo próprio XSD do modal, também como `REGRA_LEIAUTE`, antes de gravar ou transmitir.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.mdfe import rodoviario
from app.mdfe.gerador import DadosMDFe, Descarga, Emitente, MunicipioCarregamento

#: `TUf` do MDF-e: as 27 UFs e `EX` (exterior).
UF = Literal[
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA", "PB",
    "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO", "EX",
]  # fmt: skip
#: `TPlaca`, com as âncoras que o XSD aplica implicitamente.
Placa = Annotated[str, Field(pattern=r"^([A-Z]{2,3}[0-9]{4}|[A-Z]{3,4}[0-9]{3}|[A-Z0-9]{7})$")]
Cpf = Annotated[str, Field(pattern=r"^[0-9]{11}$")]
#: `TCnpj`/`TCnpjOpc` preenchido: numérico ou alfanumérico (12 posições e 2 dígitos).
Cnpj = Annotated[str, Field(pattern=r"^[A-Z0-9]{12}[0-9]{2}$")]
Rntrc = Annotated[str, Field(pattern=r"^[0-9]{8}$")]
Nome = Annotated[str, Field(min_length=2, max_length=60)]
#: `TDec_1302`: até 13 inteiros e 2 decimais, zero aceito.
Dinheiro = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=2)]
#: `TDec_1302Opc`: como `TDec_1302`, mas zero não é aceito.
DinheiroPositivo = Annotated[Decimal, Field(gt=0, max_digits=15, decimal_places=2)]
#: `tara` e `capKG`: `0|[1-9][0-9]{0,5}`.
Quilos = Annotated[int, Field(ge=0, le=999_999)]
#: `capM3`: `0|[1-9][0-9]{0,2}`.
MetrosCubicos = Annotated[int, Field(ge=0, le=999)]
CodigoInterno = Annotated[str, Field(min_length=1, max_length=10)]
Renavam = Annotated[str, Field(pattern=r"^[0-9]{9,11}$")]
#: `tpCar`: 00 não aplicável, 01 aberta, 02 fechada/baú, 03 granelera, 04 porta container, 05 sider.
TipoCarroceria = Literal["00", "01", "02", "03", "04", "05"]


class _Modal(BaseModel):
    """Campo desconhecido é recusado: um grupo opcional com nome errado sumiria do XML sem aviso."""

    model_config = ConfigDict(extra="forbid")


def _exatamente_um(modelo: BaseModel, campos: tuple[str, ...], grupo: str) -> None:
    informados = [campo for campo in campos if getattr(modelo, campo) is not None]
    if len(informados) != 1:
        raise ValueError(f"{grupo}: informe exatamente um de {', '.join(campos)}")


class CondutorIn(_Modal):
    nome: Nome
    cpf: Cpf

    def para_dominio(self) -> rodoviario.Condutor:
        return rodoviario.Condutor(nome=self.nome, cpf=self.cpf)


class ProprietarioIn(_Modal):
    """`prop`: só quando o veículo não pertence ao emitente."""

    cpf: Cpf | None = None
    cnpj: Cnpj | None = None
    rntrc: Rntrc
    nome: str = Field(min_length=1, max_length=60)
    #: `TIeDest`; IE e UF vão juntas ou nenhuma das duas.
    ie: str | None = Field(default=None, pattern=r"^([0-9]{0,14}|ISENTO|PR[0-9]{4,8})$")
    uf: UF | None = None
    tipo: Literal["0", "1", "2"] = Field(
        description="tpProp: 0 TAC agregado, 1 TAC independente, 2 outros"
    )

    @model_validator(mode="after")
    def _escolhas(self) -> ProprietarioIn:
        _exatamente_um(self, ("cpf", "cnpj"), "proprietário")
        if (self.ie is None) != (self.uf is None):
            raise ValueError("proprietário: IE e UF são informadas juntas ou nenhuma das duas")
        return self

    def para_dominio(self) -> rodoviario.Proprietario:
        return rodoviario.Proprietario(
            rntrc=self.rntrc,
            nome=self.nome,
            tipo=self.tipo,
            cpf=self.cpf,
            cnpj=self.cnpj,
            ie=self.ie,
            uf=self.uf,
        )


class VeiculoTracaoIn(_Modal):
    codigo_interno: CodigoInterno | None = None
    placa: Placa
    renavam: Renavam | None = None
    tara: Quilos
    capacidade_kg: Quilos | None = None
    capacidade_m3: MetrosCubicos | None = None
    proprietario: ProprietarioIn | None = None
    condutores: tuple[CondutorIn, ...] = Field(min_length=1, max_length=10)
    tipo_rodado: Literal["01", "02", "03", "04", "05", "06"] = Field(
        description="tpRod: 01 truck, 02 toco, 03 cavalo mecânico, 04 VAN, 05 utilitário, 06 outros"
    )
    tipo_carroceria: TipoCarroceria
    uf: UF | None = None

    def para_dominio(self) -> rodoviario.VeiculoTracao:
        return rodoviario.VeiculoTracao(
            placa=self.placa,
            tara=self.tara,
            tipo_rodado=self.tipo_rodado,
            tipo_carroceria=self.tipo_carroceria,
            condutores=tuple(c.para_dominio() for c in self.condutores),
            codigo_interno=self.codigo_interno,
            renavam=self.renavam,
            capacidade_kg=self.capacidade_kg,
            capacidade_m3=self.capacidade_m3,
            proprietario=self.proprietario.para_dominio() if self.proprietario else None,
            uf=self.uf,
        )


class ReboqueIn(_Modal):
    codigo_interno: CodigoInterno | None = None
    placa: Placa
    renavam: Renavam | None = None
    tara: Quilos
    #: No reboque a capacidade em kg é obrigatória.
    capacidade_kg: Quilos
    capacidade_m3: MetrosCubicos | None = None
    proprietario: ProprietarioIn | None = None
    tipo_carroceria: TipoCarroceria
    uf: UF | None = None

    def para_dominio(self) -> rodoviario.Reboque:
        return rodoviario.Reboque(
            placa=self.placa,
            tara=self.tara,
            capacidade_kg=self.capacidade_kg,
            tipo_carroceria=self.tipo_carroceria,
            codigo_interno=self.codigo_interno,
            renavam=self.renavam,
            capacidade_m3=self.capacidade_m3,
            proprietario=self.proprietario.para_dominio() if self.proprietario else None,
            uf=self.uf,
        )


class CiotIn(_Modal):
    codigo: str | None = Field(default=None, pattern=r"^[0-9]{12}$")
    cpf: Cpf | None = None
    cnpj: Cnpj | None = None

    @model_validator(mode="after")
    def _responsavel(self) -> CiotIn:
        _exatamente_um(self, ("cpf", "cnpj"), "CIOT")
        return self

    def para_dominio(self) -> rodoviario.Ciot:
        return rodoviario.Ciot(codigo=self.codigo, cpf=self.cpf, cnpj=self.cnpj)


class DispositivoValePedagioIn(_Modal):
    cnpj_fornecedor: Cnpj
    cnpj_pagador: Cnpj | None = None
    cpf_pagador: Cpf | None = None
    numero_compra: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    valor: Dinheiro
    tipo: Literal["01", "04"] | None = Field(
        default=None, description="tpValePed: 01 TAG, 04 leitura de placa"
    )

    @model_validator(mode="after")
    def _pagador(self) -> DispositivoValePedagioIn:
        if self.cnpj_pagador is not None and self.cpf_pagador is not None:
            raise ValueError("vale-pedágio: informe CNPJ ou CPF do pagador, não os dois")
        return self

    def para_dominio(self) -> rodoviario.DispositivoValePedagio:
        return rodoviario.DispositivoValePedagio(
            cnpj_fornecedor=self.cnpj_fornecedor,
            valor=self.valor,
            cnpj_pagador=self.cnpj_pagador,
            cpf_pagador=self.cpf_pagador,
            numero_compra=self.numero_compra,
            tipo=self.tipo,
        )


class ValePedagioIn(_Modal):
    dispositivos: tuple[DispositivoValePedagioIn, ...] = Field(min_length=1)
    categoria_combinacao: (
        Literal["02", "04", "06", "07", "08", "10", "11", "12", "13", "14"] | None
    ) = Field(default=None, description="categCombVeic (número de eixos do veículo comercial)")

    def para_dominio(self) -> rodoviario.ValePedagio:
        return rodoviario.ValePedagio(
            dispositivos=tuple(d.para_dominio() for d in self.dispositivos),
            categoria_combinacao=self.categoria_combinacao,
        )


class ContratoIn(_Modal):
    numero: str = Field(min_length=2, max_length=20)
    valor_global: DinheiroPositivo

    def para_dominio(self) -> rodoviario.Contrato:
        return rodoviario.Contrato(numero=self.numero, valor_global=self.valor_global)


class ContratanteIn(_Modal):
    nome: Nome | None = None
    cpf: Cpf | None = None
    cnpj: Cnpj | None = None
    id_estrangeiro: str | None = Field(default=None, min_length=2, max_length=20)
    contrato: ContratoIn | None = None

    @model_validator(mode="after")
    def _identificacao(self) -> ContratanteIn:
        _exatamente_um(self, ("cpf", "cnpj", "id_estrangeiro"), "contratante")
        return self

    def para_dominio(self) -> rodoviario.Contratante:
        return rodoviario.Contratante(
            nome=self.nome,
            cpf=self.cpf,
            cnpj=self.cnpj,
            id_estrangeiro=self.id_estrangeiro,
            contrato=self.contrato.para_dominio() if self.contrato else None,
        )


class ComponentePagamentoIn(_Modal):
    tipo: Literal["01", "02", "03", "04", "99"] = Field(
        description="tpComp: 01 vale-pedágio, 02 impostos/taxas, 03 despesas, 04 frete, 99 outros"
    )
    valor: Dinheiro
    descricao: Nome | None = None

    def para_dominio(self) -> rodoviario.ComponentePagamento:
        return rodoviario.ComponentePagamento(
            tipo=self.tipo, valor=self.valor, descricao=self.descricao
        )


class ParcelaIn(_Modal):
    numero: int = Field(ge=1, le=999, description="nParcela, sai com três algarismos (001)")
    vencimento: date
    valor: DinheiroPositivo

    def para_dominio(self) -> rodoviario.Parcela:
        return rodoviario.Parcela(numero=self.numero, vencimento=self.vencimento, valor=self.valor)


class BancoIn(_Modal):
    codigo_banco: str = Field(min_length=3, max_length=5)
    codigo_agencia: str = Field(min_length=1, max_length=10)


class PagamentoIn(_Modal):
    """`infPag`. Dados bancários: `banco`, **ou** `cnpj_ipef`, **ou** `pix` — exatamente um."""

    nome: Nome | None = None
    cpf: Cpf | None = None
    cnpj: Cnpj | None = None
    id_estrangeiro: str | None = Field(default=None, min_length=5, max_length=20)
    componentes: tuple[ComponentePagamentoIn, ...] = Field(min_length=1)
    valor_contrato: Dinheiro
    alto_desempenho: bool = False
    forma_pagamento: Literal["0", "1"] = Field(description="indPag: 0 à vista, 1 a prazo")
    valor_adiantamento: Dinheiro | None = None
    antecipa_adiantamento: bool = False
    parcelas: tuple[ParcelaIn, ...] = ()
    tipo_antecipacao: Literal["0", "1", "2"] | None = Field(
        default=None,
        description="tpAntecip: 0 não permite, 1 permite, 2 permite mediante confirmação",
    )
    banco: BancoIn | None = None
    cnpj_ipef: Cnpj | None = None
    pix: Nome | None = None

    @model_validator(mode="after")
    def _escolhas(self) -> PagamentoIn:
        _exatamente_um(self, ("cpf", "cnpj", "id_estrangeiro"), "pagamento")
        _exatamente_um(self, ("banco", "cnpj_ipef", "pix"), "dados bancários do pagamento")
        return self

    def para_dominio(self) -> rodoviario.Pagamento:
        return rodoviario.Pagamento(
            componentes=tuple(c.para_dominio() for c in self.componentes),
            valor_contrato=self.valor_contrato,
            forma_pagamento=self.forma_pagamento,
            nome=self.nome,
            cpf=self.cpf,
            cnpj=self.cnpj,
            id_estrangeiro=self.id_estrangeiro,
            alto_desempenho=self.alto_desempenho,
            valor_adiantamento=self.valor_adiantamento,
            antecipa_adiantamento=self.antecipa_adiantamento,
            parcelas=tuple(p.para_dominio() for p in self.parcelas),
            tipo_antecipacao=self.tipo_antecipacao,
            codigo_banco=self.banco.codigo_banco if self.banco else None,
            codigo_agencia=self.banco.codigo_agencia if self.banco else None,
            cnpj_ipef=self.cnpj_ipef,
            pix=self.pix,
        )


class AnttIn(_Modal):
    """`infANTT`. O RNTRC do emitente é exigido pelo MOC (F108) na operação interestadual."""

    rntrc: Rntrc | None = None
    ciots: tuple[CiotIn, ...] = ()
    vale_pedagio: ValePedagioIn | None = None
    contratantes: tuple[ContratanteIn, ...] = ()
    pagamentos: tuple[PagamentoIn, ...] = ()

    def para_dominio(self) -> rodoviario.InformacoesANTT:
        return rodoviario.InformacoesANTT(
            rntrc=self.rntrc,
            ciots=tuple(c.para_dominio() for c in self.ciots),
            vale_pedagio=self.vale_pedagio.para_dominio() if self.vale_pedagio else None,
            contratantes=tuple(c.para_dominio() for c in self.contratantes),
            pagamentos=tuple(p.para_dominio() for p in self.pagamentos),
        )


class ModalRodoviarioIn(_Modal):
    """`infModal/rodo` do MDF-e 3.00."""

    antt: AnttIn | None = None
    veiculo_tracao: VeiculoTracaoIn
    reboques: tuple[ReboqueIn, ...] = Field(default=(), max_length=3)
    codigo_agendamento_porto: str | None = Field(default=None, min_length=1, max_length=16)
    lacres: tuple[Annotated[str, Field(min_length=1, max_length=20)], ...] = ()

    def para_dominio(self) -> rodoviario.ModalRodoviario:
        return rodoviario.ModalRodoviario(
            veiculo_tracao=self.veiculo_tracao.para_dominio(),
            antt=self.antt.para_dominio() if self.antt else None,
            reboques=tuple(r.para_dominio() for r in self.reboques),
            codigo_agendamento_porto=self.codigo_agendamento_porto,
            lacres=self.lacres,
        )


class EmitenteIn(BaseModel):
    cnpj: str = Field(min_length=14, max_length=14)
    nome: str = Field(min_length=1, max_length=60)
    ie: str = Field(min_length=2, max_length=14)
    municipio_ibge: str = Field(min_length=7, max_length=7, pattern=r"^\d{7}$")
    municipio: str = Field(min_length=1, max_length=60)
    uf: str = Field(min_length=2, max_length=2)
    logradouro: str = Field(default="RUA A", max_length=60)
    numero: str = Field(default="S/N", max_length=60)
    bairro: str = Field(default="CENTRO", max_length=60)

    def para_dominio(self) -> Emitente:
        return Emitente(
            cnpj=self.cnpj,
            nome=self.nome,
            ie=self.ie,
            municipio_ibge=self.municipio_ibge,
            municipio=self.municipio,
            uf=self.uf,
            logradouro=self.logradouro,
            numero=self.numero,
            bairro=self.bairro,
        )


class MunicipioCarregamentoIn(BaseModel):
    codigo_ibge: str = Field(min_length=7, max_length=7, pattern=r"^\d{7}$")
    nome: str = Field(min_length=1, max_length=60)

    def para_dominio(self) -> MunicipioCarregamento:
        return MunicipioCarregamento(codigo_ibge=self.codigo_ibge, nome=self.nome)


class DescargaIn(BaseModel):
    codigo_ibge: str = Field(min_length=7, max_length=7, pattern=r"^\d{7}$")
    nome: str = Field(min_length=1, max_length=60)
    chaves_nfe: tuple[str, ...] = Field(min_length=1)

    @field_validator("chaves_nfe")
    @classmethod
    def _chaves_validas(cls, valor: tuple[str, ...]) -> tuple[str, ...]:
        for chave in valor:
            if len(chave) != 44 or not chave.isdigit():
                raise ValueError("cada chave de NF-e deve ter 44 dígitos")
        return valor

    def para_dominio(self) -> Descarga:
        return Descarga(codigo_ibge=self.codigo_ibge, nome=self.nome, chaves_nfe=self.chaves_nfe)


class MDFeIn(BaseModel):
    """Pedido de MDF-e (modelo 58, modal rodoviário).

    **Mudança não aditiva:** `modal_rodoviario` é obrigatório. O `mdfeModalRodoviario_v3.00.xsd` exige o veículo
    de tração com placa, tara, de 1 a 10 condutores, tipo de rodado e tipo de carroceria; sem isso o MDF-e saía
    com `<rodo/>` vazio, que o autorizador recusa. MDF-e fora do leiaute (XSD do documento, XSD do modal ou regra
    do MOC conferível localmente) é recusado com `REGRA_LEIAUTE`, sem gravar nem transmitir.
    """

    #: Omitidos, o motor reserva a próxima sequência e compõe a chave localmente.
    numero: int | None = Field(default=None, ge=1, le=999_999_999)
    serie: int = Field(ge=0, le=999)
    chave: str | None = Field(default=None, min_length=44, max_length=44, pattern=r"^\d{44}$")
    emitente: EmitenteIn
    uf_inicio: str = Field(min_length=2, max_length=2)
    uf_fim: str = Field(min_length=2, max_length=2)
    municipios_carregamento: tuple[MunicipioCarregamentoIn, ...] = Field(min_length=1)
    valor_carga: Decimal = Field(gt=0)
    peso: Decimal = Field(gt=0)
    data_emissao: datetime
    descargas: tuple[DescargaIn, ...] = Field(min_length=1)
    #: Obrigatório: sem veículo de tração e condutor o XSD do modal (e o autorizador) recusa o MDF-e.
    modal_rodoviario: ModalRodoviarioIn

    def para_dominio(self, *, ambiente: str) -> DadosMDFe:
        """Domínio do gerador. `ambiente` ("1"/"2") vem de quem escolhe o endpoint e grava o documento."""
        if self.numero is None or self.chave is None:
            raise ValueError("número e chave devem ser preenchidos antes de converter para domínio")
        return DadosMDFe(
            numero=self.numero,
            serie=self.serie,
            chave=self.chave,
            emitente=self.emitente.para_dominio(),
            uf_inicio=self.uf_inicio,
            uf_fim=self.uf_fim,
            municipios_carregamento=tuple(m.para_dominio() for m in self.municipios_carregamento),
            valor_carga=self.valor_carga,
            peso=self.peso,
            data_emissao=self.data_emissao,
            descargas=tuple(d.para_dominio() for d in self.descargas),
            ambiente=ambiente,
            modal_rodoviario=self.modal_rodoviario.para_dominio(),
        )
