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

`tipo_emitente` (`ide/tpEmit`) é **obrigatório** (mudança não aditiva): o XSD o exige e ele decide quais documentos o
MDF-e relaciona (CT-e ou NF-e, regras F14 a F16 do MOC) e quais grupos o autorizador cobra (seguro, produto
predominante, contratante, CIOT). Até aqui o motor o fixava em 1 (prestador) e relacionava NF-e — combinação que o
autorizador recusa (F14, rejeição 638). Os grupos novos (`tipo_transportador`, `ufs_percurso`, `seguros`,
`produto_predominante`, `descargas[].chaves_cte`) são opcionais no XSD; quando a regra do MOC os exige para o tipo de
emitente, a recusa é `REGRA_LEIAUTE` com a regra citada (`app.mdfe.documento`).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.contrato_v2.tipos import Estrito
from app.core.idempotencia_corpo import Antes
from app.core.identificadores import ChaveDeAcesso, Cnpj, CnpjNormalizado
from app.cte.pedido_comum import UF as SiglaUf
from app.mdfe import documento, rodoviario
from app.mdfe.gerador import DadosMDFe, Descarga, Emitente, MunicipioCarregamento
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, forma_chave, normalizar_chave

#: `TUf` do MDF-e: as 27 UFs e `EX` (exterior).
UF = Literal[
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA", "PB",
    "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO", "EX",
]  # fmt: skip
#: `TPlaca`, com as âncoras que o XSD aplica implicitamente.
Placa = Annotated[str, Field(pattern=r"^([A-Z]{2,3}[0-9]{4}|[A-Z]{3,4}[0-9]{3}|[A-Z0-9]{7})$")]
Cpf = Annotated[str, Field(pattern=r"^[0-9]{11}$")]
#: `TCnpj`/`TCnpjOpc` preenchido: numérico ou alfanumérico (12 posições e 2 dígitos), da função comum.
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
    """`infANTT`. O RNTRC do emitente é exigido pelo MOC (F108) na operação interestadual com `tpEmit` 1 ou 3; o
    CIOT, para prestador, globalizado e carga própria com `tipo_transportador` (NT MDF-e 2026.001, rejeição 684)."""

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


class EmitenteIn(Estrito):
    #: CNPJ (alfanumérico aceito); máscara e minúscula viram a forma canônica.
    cnpj: CnpjNormalizado = Field(min_length=14, max_length=14)
    nome: str = Field(min_length=1, max_length=60)
    ie: str = Field(min_length=2, max_length=14)
    municipio_ibge: str = Field(min_length=7, max_length=7, pattern=r"^[0-9]{7}$")
    municipio: str = Field(min_length=1, max_length=60)
    #: Entra na chave (`cUF`) antes de o XSD conferir o documento.
    uf: SiglaUf
    # `enderEmit` do XSD: xLgr e xBairro de 2 a 60, nro de 1 a 60, sem padrão (o motor não inventa endereço).
    logradouro: Annotated[str, Antes("RUA A")] = Field(min_length=2, max_length=60)
    numero: Annotated[str, Antes("S/N")] = Field(min_length=1, max_length=60)
    bairro: Annotated[str, Antes("CENTRO")] = Field(min_length=2, max_length=60)
    nome_fantasia: str | None = Field(default=None, min_length=1, max_length=60)
    complemento: str | None = Field(default=None, min_length=1, max_length=60)
    cep: str | None = Field(default=None, pattern=r"^[0-9]{8}$")
    fone: str | None = Field(default=None, pattern=r"^[0-9]{7,12}$")
    email: str | None = Field(default=None, min_length=1, max_length=60)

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
            nome_fantasia=self.nome_fantasia,
            complemento=self.complemento,
            cep=self.cep,
            fone=self.fone,
            email=self.email,
        )


class MunicipioCarregamentoIn(Estrito):
    codigo_ibge: str = Field(min_length=7, max_length=7, pattern=r"^[0-9]{7}$")
    nome: str = Field(min_length=1, max_length=60)

    def para_dominio(self) -> MunicipioCarregamento:
        return MunicipioCarregamento(codigo_ibge=self.codigo_ibge, nome=self.nome)


class ConhecimentoIn(Estrito):
    """`infCTe` com a prestação parcial de um CT-e Simplificado (NT MDF-e 2024.002 v1.01)."""

    chave: ChaveDeAcesso
    prestacao_parcial: bool = Field(
        default=False,
        description="indPrestacaoParcial: exige nfes_parciais; só para CT-e Simplificado (524)",
    )
    nfes_parciais: tuple[ChaveDeAcesso, ...] = Field(
        default=(), description="infNFePrestParcial/chNFe: NF-e do CT-e entregues nesta prestação"
    )

    @model_validator(mode="after")
    def _juntos(self) -> ConhecimentoIn:
        if self.prestacao_parcial != bool(self.nfes_parciais):
            raise ValueError("prestacao_parcial e nfes_parciais vão juntos (mesmo grupo do XSD)")
        return self

    def para_dominio(self) -> documento.Conhecimento:
        return documento.Conhecimento(chave=self.chave, nfes_parciais=self.nfes_parciais)


class DescargaIn(Estrito):
    """`infMunDescarga`. CT-e (`infCTe`) para o prestador de serviço de transporte; NF-e (`infNFe`) para o carga
    própria e para quem emitirá CT-e globalizado (MOC, F14 a F16). Ao menos uma chave por município (F26), salvo no
    carregamento posterior."""

    codigo_ibge: str = Field(min_length=7, max_length=7, pattern=r"^[0-9]{7}$")
    nome: str = Field(min_length=1, max_length=60)
    chaves_nfe: tuple[str, ...] = Field(default=(), max_length=20_000)
    chaves_cte: tuple[str, ...] = Field(
        default=(),
        max_length=20_000,
        description="chaves de CT-e (infCTe): documentos do prestador de serviço de transporte (tipo_emitente 1)",
    )
    #: Sem padrão vazio: entraria no hash da idempotência dos pedidos gravados antes do campo.
    conhecimentos: tuple[ConhecimentoIn, ...] | None = Field(
        default=None,
        max_length=20_000,
        description="infCTe com prestação parcial; o CT-e sem ela pode vir aqui ou em chaves_cte",
    )

    @field_validator("chaves_nfe", "chaves_cte")
    @classmethod
    def _chaves_validas(cls, valor: tuple[str, ...]) -> tuple[str, ...]:
        canonicas = tuple(normalizar_chave(chave) for chave in valor)
        for chave in canonicas:
            if not forma_chave(chave):
                raise ValueError(f"cada chave de CT-e ou NF-e: {MENSAGEM_CHAVE_INVALIDA}")
        return canonicas

    def para_dominio(self) -> Descarga:
        return Descarga(
            codigo_ibge=self.codigo_ibge,
            nome=self.nome,
            chaves_nfe=self.chaves_nfe,
            chaves_cte=self.chaves_cte,
            conhecimentos=tuple(c.para_dominio() for c in self.conhecimentos or ()),
        )


class SeguradoraIn(_Modal):
    """`infSeg`: nome (`xSeg`) e CNPJ da seguradora."""

    nome: str = Field(min_length=1, max_length=30)
    #: `TCnpjOpc`. O MOC (F92) o exige para `tipo_emitente` 1 e 3.
    cnpj: Cnpj | None = None


class SeguroIn(_Modal):
    """`seg`: seguro da carga. Para `tipo_emitente` 1 e 3 o MOC o exige completo (F91 a F93)."""

    responsavel: Literal["1", "2"] = Field(
        description="respSeg: 1 emitente do MDF-e, 2 responsável pela contratação do transporte (contratante)"
    )
    cnpj_responsavel: Cnpj | None = None
    cpf_responsavel: Cpf | None = None
    seguradora: SeguradoraIn | None = None
    apolice: str | None = Field(default=None, min_length=1, max_length=20)
    averbacoes: tuple[Annotated[str, Field(min_length=1, max_length=40)], ...] = ()

    @model_validator(mode="after")
    def _responsavel(self) -> SeguroIn:
        if self.cnpj_responsavel is not None and self.cpf_responsavel is not None:
            raise ValueError("seguro: informe CNPJ ou CPF do responsável, não os dois")
        return self

    def para_dominio(self) -> documento.Seguro:
        return documento.Seguro(
            responsavel=self.responsavel,
            cnpj_responsavel=self.cnpj_responsavel,
            cpf_responsavel=self.cpf_responsavel,
            seguradora=self.seguradora.nome if self.seguradora else None,
            cnpj_seguradora=self.seguradora.cnpj if self.seguradora else None,
            apolice=self.apolice,
            averbacoes=self.averbacoes,
        )


#: `TLatitude` e `TLongitude`, com as âncoras que o XSD aplica implicitamente.
Latitude = Annotated[
    str,
    Field(pattern=r"^-?([0-9]|[1-8][0-9])\.[0-9]{6}$|^-?90\.[0-9]{6}$"),
]
Longitude = Annotated[
    str,
    Field(pattern=r"^-?([0-9]|[1-9][0-9]|1[0-7][0-9])\.[0-9]{6}$|^-?180\.[0-9]{6}$"),
]


class LocalLotacaoIn(_Modal):
    """`infLocalCarrega`/`infLocalDescarrega`: `cep` **ou** `latitude` e `longitude`."""

    cep: str | None = Field(default=None, pattern=r"^[0-9]{8}$")
    latitude: Latitude | None = None
    longitude: Longitude | None = None

    @model_validator(mode="after")
    def _escolha(self) -> LocalLotacaoIn:
        coordenadas = (self.latitude is not None, self.longitude is not None)
        if self.cep is not None and any(coordenadas):
            raise ValueError("local da carga lotação: informe o CEP ou as coordenadas, não os dois")
        if self.cep is None and coordenadas != (True, True):
            raise ValueError("local da carga lotação: informe o CEP ou latitude e longitude juntas")
        return self

    def para_dominio(self) -> documento.Local:
        return documento.Local(cep=self.cep, latitude=self.latitude, longitude=self.longitude)


class LotacaoIn(_Modal):
    """`infLotacao`: obrigatório para `tipo_emitente` 1 e 3 quando o MDF-e tem um único DF-e (F55)."""

    carregamento: LocalLotacaoIn
    descarregamento: LocalLotacaoIn

    def para_dominio(self) -> documento.Lotacao:
        return documento.Lotacao(
            carregamento=self.carregamento.para_dominio(),
            descarregamento=self.descarregamento.para_dominio(),
        )


class ProdutoPredominanteIn(_Modal):
    """`prodPred`: obrigatório para `tipo_emitente` 1 e 3 (F54); com NCM e lotação na carga lotação (F55, F55a)."""

    tipo_carga: Literal["01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "12"] = (
        Field(
            description=(
                "tpCarga: 01 granel sólido, 02 granel líquido, 03 frigorificada, 04 conteinerizada, 05 carga geral, "
                "06 neogranel, 07 a 11 perigosa (granel sólido, granel líquido, frigorificada, conteinerizada, carga "
                "geral), 12 granel pressurizada"
            )
        )
    )
    descricao: str = Field(min_length=1, max_length=120)
    gtin: str | None = Field(default=None, pattern=r"^(SEM GTIN|[0-9]{8}|[0-9]{12,14})$")
    ncm: str | None = Field(default=None, pattern=r"^([0-9]{2}|[0-9]{8})$")
    lotacao: LotacaoIn | None = None

    def para_dominio(self) -> documento.ProdutoPredominante:
        return documento.ProdutoPredominante(
            tipo_carga=self.tipo_carga,
            descricao=self.descricao,
            gtin=self.gtin,
            ncm=self.ncm,
            lotacao=self.lotacao.para_dominio() if self.lotacao else None,
        )


class MDFeIn(Estrito):
    """Pedido de MDF-e (modelo 58, modal rodoviário).

    **Mudança não aditiva:** `tipo_emitente` é obrigatório (`ide/tpEmit`, exigido pelo XSD e antes fixo em 1).

    **Mudança não aditiva:** `modal_rodoviario` é obrigatório. O `mdfeModalRodoviario_v3.00.xsd` exige o veículo
    de tração com placa, tara, de 1 a 10 condutores, tipo de rodado e tipo de carroceria; sem isso o MDF-e saía
    com `<rodo/>` vazio, que o autorizador recusa. MDF-e fora do leiaute (XSD do documento, XSD do modal ou regra
    do MOC conferível localmente) é recusado com `REGRA_LEIAUTE`, sem gravar nem transmitir.
    """

    #: Omitidos, o motor reserva a próxima sequência e compõe a chave localmente.
    numero: int | None = Field(default=None, ge=1, le=999_999_999)
    serie: int = Field(ge=0, le=999)
    chave: ChaveDeAcesso | None = None
    emitente: EmitenteIn
    uf_inicio: UF
    uf_fim: UF
    municipios_carregamento: tuple[MunicipioCarregamentoIn, ...] = Field(min_length=1)
    valor_carga: Decimal = Field(gt=0)
    peso: Decimal = Field(
        gt=0,
        description="qCarga: peso bruto total da carga, na unidade de `unidade_carga` (01 KG quando omitida)",
    )
    unidade_carga: Literal["01", "02"] | None = Field(
        default=None,
        description="cUnid do `peso`: 01 KG, 02 TON (MOC MDF-e 3.00b, Anexo I); sem valor, 01, como antes do campo",
    )
    data_emissao: datetime
    descargas: tuple[DescargaIn, ...] = Field(min_length=1)
    #: Obrigatório: sem veículo de tração e condutor o XSD do modal (e o autorizador) recusa o MDF-e.
    modal_rodoviario: ModalRodoviarioIn
    tipo_emitente: Literal["1", "2", "3"] = Field(
        description=(
            "tpEmit: 1 prestador de serviço de transporte (relaciona CT-e), 2 transportador de carga própria "
            "(relaciona NF-e), 3 prestador que emitirá CT-e globalizado (relaciona NF-e; só operação interna)"
        )
    )
    tipo_transportador: Literal["1", "2", "3"] | None = Field(
        default=None,
        description=(
            "tpTransp: 1 ETC, 2 TAC, 3 CTC. Só com proprietário do veículo de tração: TAC para CPF, ETC ou CTC para "
            "CNPJ (MOC, F18 a F20)"
        ),
    )
    ufs_percurso: tuple[UF, ...] = Field(
        default=(),
        max_length=25,
        description="infPercurso: UFs entre a de início e a de fim, na ordem da viagem (MOC, F90)",
    )
    seguros: tuple[SeguroIn, ...] = Field(
        default=(),
        description="seg: obrigatório e completo para tipo_emitente 1 e 3 (MOC, F91 a F93)",
    )
    produto_predominante: ProdutoPredominanteIn | None = Field(
        default=None,
        description=(
            "prodPred: obrigatório para tipo_emitente 1 e 3 e para 2 com tipo_transportador (MOC, F54); com um "
            "único DF-e, também lotação, NCM e pagamento (F55, NT 2025.001 F55a e F55b)"
        ),
    )

    #: Sem padrão vazio: ele entraria no hash da idempotência, e o documento gravado antes do campo viraria conflito.
    lacres: tuple[Annotated[str, Field(min_length=1, max_length=60)], ...] | None = Field(
        default=None,
        description="lacres/nLacre do MDF-e; os do veículo vão em modal_rodoviario.lacres",
    )

    carregamento_posterior: Literal[True] | None = Field(
        default=None,
        description=(
            "indCarregaPosterior: carga própria em operação interna, sem documentos; as NF-e entram pelo evento de "
            "inclusão de DF-e (110115) (MOC, F21 a F27)"
        ),
    )

    @model_validator(mode="after")
    def _documento_por_municipio(self) -> MDFeIn:
        vazios = [
            f"descargas[{n}]"
            for n, d in enumerate(self.descargas, start=1)
            if not (d.chaves_nfe or d.chaves_cte or d.conhecimentos)
        ]
        if vazios and not self.carregamento_posterior:
            raise ValueError(
                "informe ao menos uma chave de CT-e ou de NF-e em cada município de descarga (MOC, regra F26): "
                + ", ".join(vazios)
            )
        return self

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
            unidade_carga=self.unidade_carga or "01",
            lacres=self.lacres or (),
            carregamento_posterior=bool(self.carregamento_posterior),
            data_emissao=self.data_emissao,
            descargas=tuple(d.para_dominio() for d in self.descargas),
            ambiente=ambiente,
            modal_rodoviario=self.modal_rodoviario.para_dominio(),
            tipo_emitente=self.tipo_emitente,
            tipo_transportador=self.tipo_transportador,
            ufs_percurso=self.ufs_percurso,
            seguros=tuple(seguro.para_dominio() for seguro in self.seguros),
            produto_predominante=(
                self.produto_predominante.para_dominio() if self.produto_predominante else None
            ),
        )
