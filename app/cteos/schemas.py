"""Schema de entrada HTTP do CT-e OS (modelo 67).

Separado das dataclasses de domínio porque a borda precisa de erro de campo (422) antes do gerador: formatos e
tamanhos do XSD, dinheiro em `Decimal` com as casas do leiaute (nada de arredondar), datas **com fuso**.

**Não contém `tenant_id`**: o tenant vem da API key. Os valores fiscais (CFOP, CRT, ICMS, tributos federais)
são informados pelo chamador; a API não calcula tributo. O IBS/CBS (`ibscbs`, opcional) tem o formato do CT-e 57.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import AwareDatetime, Field, field_validator, model_validator

from app.contrato_v2.tipos import Estrito
from app.core.identificadores import ChaveDeAcesso, Cnpj, CnpjOuCpf
from app.cte.pedido_comum import (
    UF_OU_EXTERIOR,
    ComponenteIn,
    Dinheiro,
    DinheiroPositivo,
    EnderecoIn,
    LocalIn,
    Quantidade,
    Texto60,
)
from app.cte.pedido_comum import IcmsOSIn as IcmsIn
from app.cte.schemas import IbsCbsIn, IcmsUFFimIn
from app.cteos import MODELO, TipoServicoOS, grupos
from app.cteos.gerador import (
    DadosCTeOS,
    DocumentoReferenciado,
    Emitente,
    Fretamento,
    ModalRodoviarioOS,
    Tomador,
    TributosFederais,
    Veiculo,
)
from notasbr.chave import ChaveAcesso
from notasbr.erros import ChaveInvalida


class EmitenteOSIn(Estrito):
    #: CNPJ numérico ou alfanumérico (NT Conjunta 2025.001; `TCnpj` do CT-e 4.00).
    cnpj: Cnpj
    ie: str = Field(pattern=r"^[0-9]{2,14}$")
    nome: Texto60
    nome_fantasia: Texto60 | None = None
    crt: Literal["1", "2", "3", "4"]
    endereco: EnderecoIn
    fone: str | None = Field(default=None, pattern=r"^[0-9]{6,14}$")
    #: `tpRegimeIBSCBS` (NT CT-e 2026.005 SN v1.02, §3): 1 para o CRT 1 ou 2; 2, 3 ou 4 para o CRT 3.
    regime_ibscbs: Literal["1", "2", "3", "4"] | None = None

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
            regime_ibscbs=self.regime_ibscbs,
        )


class TomadorIn(Estrito):
    cnpj: Cnpj | None = None
    cpf: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    ie: str | None = Field(default=None, pattern=r"^([0-9]{0,14}|ISENTO)$")
    nome: Texto60
    nome_fantasia: Texto60 | None = None
    fone: str | None = Field(default=None, pattern=r"^[0-9]{6,14}$")
    endereco: EnderecoIn
    email: str | None = Field(default=None, max_length=60, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")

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


class TributosFederaisIn(Estrito):
    pis: Dinheiro | None = None
    cofins: Dinheiro | None = None
    ir: Dinheiro | None = None
    inss: Dinheiro | None = None
    csll: Dinheiro | None = None

    def para_dominio(self) -> TributosFederais:
        return TributosFederais(
            pis=self.pis, cofins=self.cofins, ir=self.ir, inss=self.inss, csll=self.csll
        )


class DocumentoReferenciadoIn(Estrito):
    chave_bpe: ChaveDeAcesso | None = None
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


class VeiculoIn(Estrito):
    placa: str = Field(pattern=r"^([A-Z]{2,3}[0-9]{4}|[A-Z]{3,4}[0-9]{3}|[A-Z0-9]{7})$")
    renavam: str | None = Field(default=None, min_length=9, max_length=11)
    uf: UF_OU_EXTERIOR | None = None

    def para_dominio(self) -> Veiculo:
        return Veiculo(placa=self.placa, renavam=self.renavam, uf=self.uf)


class FretamentoIn(Estrito):
    #: 1 = eventual, 2 = contínuo.
    tipo: Literal["1", "2"]
    dh_viagem: AwareDatetime | None = None

    def para_dominio(self) -> Fretamento:
        return Fretamento(tipo=self.tipo, dh_viagem=self.dh_viagem)


class ModalRodoviarioOSIn(Estrito):
    taf: str | None = Field(default=None, pattern=r"^[0-9]{12}$")
    nro_reg_estadual: str | None = Field(default=None, pattern=r"^[0-9]{25}$")
    veiculo: VeiculoIn | None = None
    fretamento: FretamentoIn | None = None

    @model_validator(mode="after")
    def _um_registro(self) -> ModalRodoviarioOSIn:
        # Sem nenhum dos dois vale o do cofre (`app.transportes.registro`).
        if self.taf is not None and self.nro_reg_estadual is not None:
            raise ValueError("modal leva só um: taf ou nro_reg_estadual")
        return self

    def para_dominio(self) -> ModalRodoviarioOS:
        return ModalRodoviarioOS(
            taf=self.taf,
            nro_reg_estadual=self.nro_reg_estadual,
            veiculo=self.veiculo.para_dominio() if self.veiculo else None,
            fretamento=self.fretamento.para_dominio() if self.fretamento else None,
        )


class SeguroCTeOSIn(Estrito):
    """`seg`: seguro da viagem ou da carga."""

    #: 4 emitente do CT-e, 5 tomador de serviço.
    responsavel: Literal["4", "5"]
    seguradora: str | None = Field(default=None, min_length=1, max_length=30)
    apolice: str | None = Field(default=None, min_length=1, max_length=20)

    def para_dominio(self) -> grupos.Seguro:
        return grupos.Seguro(self.responsavel, self.seguradora, self.apolice)


class FaturaIn(Estrito):
    numero: str | None = Field(default=None, min_length=1, max_length=60)
    valor_original: DinheiroPositivo | None = None
    valor_desconto: DinheiroPositivo | None = None
    valor_liquido: DinheiroPositivo | None = None

    def para_dominio(self) -> grupos.Fatura:
        return grupos.Fatura(
            self.numero, self.valor_original, self.valor_desconto, self.valor_liquido
        )


class DuplicataIn(Estrito):
    numero: str | None = Field(default=None, min_length=1, max_length=60)
    vencimento: date | None = None
    valor: DinheiroPositivo | None = None

    def para_dominio(self) -> grupos.Duplicata:
        return grupos.Duplicata(self.numero, self.vencimento, self.valor)


class CobrancaIn(Estrito):
    fatura: FaturaIn | None = None
    duplicatas: list[DuplicataIn] = Field(default_factory=list)

    def para_dominio(self) -> grupos.Cobranca:
        return grupos.Cobranca(
            fatura=self.fatura.para_dominio() if self.fatura else None,
            duplicatas=tuple(d.para_dominio() for d in self.duplicatas),
        )


class ComponenteGTVeIn(Estrito):
    #: 1 custódia, 2 embarque, 3 tempo de espera, 4 malote, 5 ad valorem, 6 outros (com `nome`).
    tipo: Literal["1", "2", "3", "4", "5", "6"]
    valor: Dinheiro
    nome: str | None = Field(default=None, min_length=1, max_length=15)

    def para_dominio(self) -> grupos.ComponenteGTVe:
        return grupos.ComponenteGTVe(self.tipo, self.valor, self.nome)


class GTVeIn(Estrito):
    """`infGTVe`: GTV-e (modelo 64) do mesmo emitente, só no transporte de valores."""

    chave: ChaveDeAcesso
    componentes: list[ComponenteGTVeIn] = Field(min_length=1)

    def para_dominio(self) -> grupos.GTVe:
        return grupos.GTVe(self.chave, tuple(c.para_dominio() for c in self.componentes))


class CTeOSIn(Estrito):
    #: Omitidos, o motor reserva a próxima sequência e compõe a chave localmente.
    numero: int | None = Field(default=None, ge=1, le=999_999_999)
    #: A numeração transacional do projeto exige série >= 1; 890-899 é faixa reservada (regra 670).
    serie: int = Field(ge=1, le=999)
    chave: ChaveDeAcesso | None = None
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
    fim: LocalIn | None = Field(
        default=None,
        description=(
            "fim da prestação: obrigatório no transporte de pessoas (751/752) e no de valores (H020a, 380; em produção "
            "para emissão desde 05/01/2026)"
        ),
    )
    percurso: list[UF_OU_EXTERIOR] = Field(default_factory=list, max_length=25)
    valor_total: Dinheiro
    valor_receber: Dinheiro
    componentes: list[ComponenteIn] = Field(default_factory=list)
    icms: IcmsIn
    icms_uf_fim: IcmsUFFimIn | None = Field(
        default=None,
        description=(
            "ICMSUFFim: partilha com a UF de término, na prestação interestadual a consumidor final não contribuinte "
            "(MOC CT-e 4.00, Anexo I, CT-e OS, item 124)"
        ),
    )
    valor_total_tributos: Dinheiro | None = None
    informacoes_fisco: str | None = Field(default=None, min_length=1, max_length=2000)
    tributos_federais: TributosFederaisIn | None = None
    ibscbs: IbsCbsIn | None = Field(
        default=None,
        description="opcional: a exigência do grupo é futura, sem data (NT CT-e 2025.001 v1.14b §5, 001/310)",
    )
    valor_total_dfe: Dinheiro | None = Field(
        default=None,
        description="vTotDFe: obrigatório com ibscbs (360); vTPrest até 28/02/2027, mais IBS e CBS desde 01/03/2027 (365)",
    )
    valor_liquido: Dinheiro | None = Field(
        default=None,
        description="vTPrestLiq: valor da prestação sem tributos (NT CT-e 2026.004 §2)",
    )
    descricao_servico: str | None = Field(
        min_length=1,
        max_length=30,
        description="xDescServ; nulo só no complementar (tipo_cte 1), que não tem infCTeNorm",
    )
    quantidade: Quantidade | None = None
    modal: ModalRodoviarioOSIn | None = None
    documentos_referenciados: list[DocumentoReferenciadoIn] = Field(default_factory=list)
    observacoes: str | None = Field(default=None, min_length=1, max_length=2000)
    versao_processo: str | None = Field(
        default=None,
        min_length=1,
        max_length=20,
        description="verProc: versão do aplicativo que emite; sem valor, a deste serviço",
    )
    # Os campos abaixo nascem sem padrão: um valor entraria no hash da idempotência dos pedidos já gravados.
    tipo_cte: Literal["0", "1", "3"] | None = Field(
        default=None,
        description=(
            "tpCTe: 0 normal (sem valor, este), 1 complementar (chaves_complementadas) e 3 substituição "
            "(chave_substituido)"
        ),
    )
    chaves_complementadas: list[ChaveDeAcesso] | None = Field(default=None, max_length=10)
    chave_substituido: ChaveDeAcesso | None = None
    chave_cancelado: ChaveDeAcesso | None = Field(
        default=None, description="refCTeCanc: só no transporte de valores"
    )
    seguros: list[SeguroCTeOSIn] | None = None
    cobranca: CobrancaIn | None = None
    gtves: list[GTVeIn] | None = Field(
        default=None,
        description="infGTVe: obrigatório no transporte de valores, normal ou de substituição (927), e só nele (881)",
    )
    autorizados_xml: list[CnpjOuCpf] | None = Field(default=None, max_length=10)

    @model_validator(mode="before")
    @classmethod
    def _descricao_pelo_tipo(cls, dados: Any) -> Any:
        """O contrato da v1 mantém o campo obrigatório; quem o omite é conferido pelo `tpCTe` (rejeição 458)."""
        return {"descricao_servico": None, **dados} if isinstance(dados, dict) else dados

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
            icms_uf_fim=self.icms_uf_fim.para_dominio() if self.icms_uf_fim else None,
            valor_total_tributos=self.valor_total_tributos,
            informacoes_fisco=self.informacoes_fisco,
            tributos_federais=(
                self.tributos_federais.para_dominio() if self.tributos_federais else None
            ),
            ibscbs=self.ibscbs.para_dominio() if self.ibscbs else None,
            valor_total_dfe=self.valor_total_dfe,
            valor_liquido=self.valor_liquido,
            descricao_servico=self.descricao_servico,
            quantidade=self.quantidade,
            modal=self.modal.para_dominio() if self.modal else None,
            documentos_referenciados=tuple(
                documento.para_dominio() for documento in self.documentos_referenciados
            ),
            observacoes=self.observacoes,
            versao_processo=self.versao_processo,
            tipo_cte=self.tipo_cte or grupos.NORMAL,
            chaves_complementadas=tuple(self.chaves_complementadas or ()),
            chave_substituido=self.chave_substituido,
            chave_cancelado=self.chave_cancelado,
            seguros=tuple(seguro.para_dominio() for seguro in self.seguros or ()),
            cobranca=self.cobranca.para_dominio() if self.cobranca else None,
            gtves=tuple(gtve.para_dominio() for gtve in self.gtves or ()),
            autorizados_xml=tuple(self.autorizados_xml or ()),
        )


__all__ = [
    "CTeOSIn",
    "CobrancaIn",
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
