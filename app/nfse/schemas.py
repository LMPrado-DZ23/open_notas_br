"""Contratos de emissão.

`idempotency_key` é obrigatória e por tenant: é o que impede que um webhook de
pagamento reentregue gere duas notas. Todo o resto do contrato é dado de negócio.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
    model_validator,
)

from app.core.competencia import Competencia
from app.core.identificadores import Cnpj
from app.core.marca_simulada import SobreDocumento
from app.db.models.enums import AmbienteFiscal, OrigemFatura, StatusFatura
from app.db.models.nfse_lote_municipal import StatusLoteMunicipal
from app.nfse.competencia import DataCompetencia, conferir_mes
from app.tributario.aviso_total_dfe import AvisoOut
from notasbr.cadastros import MENSAGEM_CNPJ_INVALIDO, cnpj_valido, normalizar_cnpj


def _documento_do_tomador(valor: str) -> str:
    """Documento com letra só pode ser CNPJ alfanumérico (CPF é só dígitos): o DV precisa conferir. O de dígitos
    segue como antes (o motor não o conferia neste ponto)."""
    canonico = normalizar_cnpj(valor)
    if any(c.isalpha() for c in canonico) and not cnpj_valido(canonico):
        raise ValueError(
            f"documento do tomador: {MENSAGEM_CNPJ_INVALIDO} (dígito verificador não confere)"
        )
    return valor


DocumentoDoTomador = Annotated[str, Field(max_length=20), AfterValidator(_documento_do_tomador)]

# ---------------------------------------------------------------------------------------------------------------
# Grupos da NT 009 (DPS nacional). Domínios e tamanhos copiados de `tiposSimples_v1.02.xsd`/`tiposComplexos_v1.02.xsd`
# (iguais no 1.01 da NT 009); as fórmulas e as regras entre campos são conferidas por `app/nfse/dps.py` na montagem.
# ---------------------------------------------------------------------------------------------------------------
Valor = Annotated[Decimal, Field(ge=0, max_digits=17, decimal_places=2)]
Texto150 = Annotated[str, Field(min_length=1, max_length=150)]
Texto255 = Annotated[str, Field(min_length=1, max_length=255)]
Municipio = Annotated[str, Field(pattern=r"^[0-9]{7}$")]
Cep = Annotated[str, Field(pattern=r"^[0-9]{5}-?[0-9]{3}$")]


class _Grupo(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DfeNacionalIn(_Grupo):
    """`dFeNacional`: documento do repositório nacional (1 NFS-e, 2 NF-e, 3 CT-e, 9 outro)."""

    tipo_chave: Literal["1", "2", "3", "9"]
    chave: str = Field(..., min_length=1, max_length=50)
    x_tipo_chave: Texto255 | None = None


class DocFiscalOutroIn(_Grupo):
    """`docFiscalOutro`: documento fiscal fora do repositório nacional."""

    c_mun: Municipio
    numero: Texto255
    descricao: Texto255


class DocOutroIn(_Grupo):
    """`docOutro`: documento não fiscal."""

    numero: Texto255
    descricao: Texto255


class FornecedorIn(_Grupo):
    """`fornec`: quem forneceu o documento que ajusta a base."""

    documento: str = Field(..., pattern=r"^[0-9./-]{11,18}$", description="CNPJ ou CPF")
    nome: str = Field(..., min_length=1, max_length=300)


class DocumentoAjusteBCIn(_Grupo):
    """`docAjusteBC` (NT 009 v1.02 item 2.3): exatamente um entre `dfe_nacional`, `doc_fiscal_outro` e `doc_outro`."""

    tp_ajuste: Literal[
        "2", "5", "6", "7", "8", "9", "99", "101", "102", "103", "104", "105", "199"
    ] = Field(..., description="`tpAjusteBC`; 1, 3 e 4 foram descontinuados (item 2.3)")
    x_tp_ajuste: Texto150 | None = None
    v_tot_doc: Valor
    v_ajuste_aplic: Valor = Field(..., description="Menor ou igual a `v_tot_doc`")
    dt_emi_doc: date | None = None
    dt_comp_doc: date | None = None
    dfe_nacional: DfeNacionalIn | None = None
    doc_fiscal_outro: DocFiscalOutroIn | None = None
    doc_outro: DocOutroIn | None = None
    fornecedor: FornecedorIn | None = None


class AjusteBCIn(_Grupo):
    """`valores/vAjusteBC` (itens 2.3 e 2.13): percentual **ou** valor do ajuste do ISSQN, e os documentos."""

    p_ajuste_issqn: Decimal | None = Field(default=None, ge=0, le=100, decimal_places=2)
    v_ajuste_issqn: Valor | None = None
    documentos: list[DocumentoAjusteBCIn] = Field(default_factory=list, max_length=1000)
    v_ajuste_ibscbs_comext: Decimal | None = Field(
        default=None,
        max_digits=17,
        decimal_places=2,
        description="Ajuste da base do IBS/CBS no comércio exterior; aceita negativo (item 2.13)",
    )


class EnderecoExteriorSimplesIn(_Grupo):
    codigo_postal: str = Field(..., min_length=1, max_length=11)
    cidade: str = Field(..., min_length=1, max_length=60)
    estado_provincia: str = Field(..., min_length=1, max_length=60)


class EnderecoEventoIn(_Grupo):
    """`atvEvento/end` e `obra/end`: CEP **ou** endereço no exterior."""

    logradouro: Texto255
    numero: str = Field(..., min_length=1, max_length=60)
    bairro: str = Field(..., min_length=1, max_length=60)
    cep: Cep | None = None
    exterior: EnderecoExteriorSimplesIn | None = None
    complemento: str | None = Field(default=None, min_length=1, max_length=156)


class AtividadeEventoIn(_Grupo):
    """`serv/atvEvento`: `id_atv_evt` **ou** `endereco`; `c_mun` só nos subitens 12.13 e 17.10 (item 2.14)."""

    nome: Texto255
    dt_ini: date
    dt_fim: date
    c_mun: Municipio | None = None
    id_atv_evt: str | None = Field(default=None, min_length=1, max_length=30)
    endereco: EnderecoEventoIn | None = None


class ObraIn(_Grupo):
    """`serv/obra`: `c_obra` (CNO ou CEI), `c_cib` **ou** `endereco`, com a inscrição imobiliária se houver."""

    c_obra: str | None = Field(default=None, min_length=1, max_length=30)
    c_cib: str | None = Field(default=None, min_length=8, max_length=8)
    endereco: EnderecoEventoIn | None = None
    insc_imob_fisc: str | None = Field(default=None, min_length=1, max_length=30)


class LocacaoImovelIn(_Grupo):
    """`imovel/gLocacao` (item 2.6)."""

    p_copropriedade: Decimal = Field(..., gt=0, le=100, decimal_places=2)
    v_tot_oper: Valor
    v_desc_incond_tot: Valor | None = None
    v_desc_cond_tot: Valor | None = None
    d_venc_orig: date | None = None


class EnderecoImovelIn(_Grupo):
    cep: Cep
    logradouro: Texto255
    numero: str = Field(..., min_length=1, max_length=60)
    complemento: str | None = Field(default=None, min_length=1, max_length=156)
    bairro: str | None = Field(default=None, min_length=1, max_length=60)


class AjusteLocacaoImovelIn(_Grupo):
    """`gAjusteBCLocImoveis`: até 1000 por unidade no 1.01 e 10 no 1.02 (conferido na montagem)."""

    tp_ajuste: Literal["01", "02", "03", "04", "99"]
    valor: Valor
    descricao: Texto150 | None = None


class UnidadeImobiliariaIn(_Grupo):
    """`gUnidImob`: `c_cib` **ou** `endereco`."""

    c_cib: str | None = Field(default=None, min_length=8, max_length=8)
    endereco: EnderecoImovelIn | None = None
    insc_imob_fisc: str | None = Field(default=None, min_length=1, max_length=30)
    ajustes: list[AjusteLocacaoImovelIn] = Field(default_factory=list, max_length=1000)


class ImovelIn(_Grupo):
    """`IBSCBS/imovel` (item 2.6, fato gerador 99.03)."""

    c_mun: Municipio
    locacao: LocacaoImovelIn | None = None
    unidades: list[UnidadeImobiliariaIn] = Field(default_factory=list, max_length=99)


class BemMovelIn(_Grupo):
    """Uma ocorrência de `IBSCBS/bensMoveis` (item 2.7, fato gerador 99.04)."""

    ncm: str = Field(..., pattern=r"^[0-9]{8}$")
    descricao: Texto150
    quantidade: int = Field(..., ge=1, le=999)


class DetalheCobrancaIn(_Grupo):
    tp_detalhe: str = Field(
        ..., pattern=r"^(0(0[1-9]|[12][0-9]|3[0-6])|999)$", description="001 a 036 ou 999"
    )
    valor: Valor
    descricao: Texto150 | None = None


class CobrancaCondominioIn(_Grupo):
    tp_cobranca: Literal["01", "02", "03", "04", "05", "99"]
    valor: Valor
    descricao: Texto150 | None = None
    detalhes: list[DetalheCobrancaIn] = Field(default_factory=list, max_length=20)


class DescontoCondominioIn(_Grupo):
    tp_desconto: Literal["1", "2"] = Field(..., description="1 incondicionado, 2 condicionado")
    descricao: Texto150
    valor: Valor


class CondominiosIn(_Grupo):
    """`IBSCBS/condominios` (item 2.15, subitem 99.05): `valor` da emissão = soma das cobranças; exige `imovel`."""

    d_venc_orig: date
    cobrancas: list[CobrancaCondominioIn] = Field(..., min_length=1, max_length=20)
    descontos: list[DescontoCondominioIn] = Field(default_factory=list, max_length=10)


class GruposNt009In(BaseModel):
    """Grupos que a DPS nacional leva além do serviço básico: os da NT 009 e o de obra.

    `imovel`, `bens_moveis` e `condominios` ficam dentro do grupo IBS/CBS: exigem a classificação (`c_nbs`,
    `c_ind_op`, `c_class_trib`) na configuração fiscal. A NFS-e municipal ABRASF 2.04 não tem nenhum deles.
    """

    ajuste_bc: AjusteBCIn | None = Field(
        default=None, description="`valores/vAjusteBC` (itens 2.3 e 2.13)"
    )
    atividade_evento: AtividadeEventoIn | None = Field(
        default=None, description="`serv/atvEvento` (item 2.14)"
    )
    obra: ObraIn | None = Field(
        default=None,
        description=(
            "`serv/obra`: obrigatório quando o serviço da configuração é de um dos subitens de obra (E0370), opcional "
            "no 99.01.01 e vedado nos outros (E0372)"
        ),
    )
    imovel: ImovelIn | None = Field(default=None, description="`IBSCBS/imovel` (item 2.6)")
    bens_moveis: list[BemMovelIn] | None = Field(
        default=None, max_length=1000, description="`IBSCBS/bensMoveis` (item 2.7)"
    )
    condominios: CondominiosIn | None = Field(
        default=None, description="`IBSCBS/condominios` (itens 2.15 e 2.19)"
    )

    def tem_grupos(self) -> bool:
        return any(getattr(self, nome) for nome in GruposNt009In.model_fields)


class EmissaoIn(GruposNt009In):
    """Pedido de emissão de NFS-e.

    Campo desconhecido é **recusado**, não ignorado: sem `extra="forbid"` um
    chamador que envia `{"tomador": {...}}` (objeto aninhado, em vez dos campos
    planos) recebe 201 e a nota sai **sem tomador** — perda silenciosa de dado
    fiscal. Descoberto na primeira emissão real em Produção Restrita; ver
    docs/REFERENCIAS.md §14.
    """

    model_config = ConfigDict(extra="forbid")

    idempotency_key: str | None = Field(
        default=None,
        min_length=8,
        max_length=128,
        description=(
            "Chave única por tenant. Pode vir no body (compatibilidade) ou no header "
            "`Idempotency-Key`; o header tem precedência. Reenvio com a mesma chave "
            "devolve a emissão existente."
        ),
        examples=["dz23-venda-8842"],
    )
    valor: Decimal = Field(..., gt=0, max_digits=15, decimal_places=2)
    descricao: str = Field(..., min_length=1, max_length=2000)
    competencia: Competencia | None = Field(
        default=None, description="AAAA-MM; vazio usa a data atual"
    )
    data_competencia: DataCompetencia | None = Field(
        default=None,
        description=(
            "AAAA-MM-DD: data da prestação do serviço, que vai na competência da nota (`dCompet` da DPS nacional ou "
            "`Competencia` do RPS municipal). Obrigatória quando `competencia` não é o mês da emissão (horário de "
            "Brasília); com as duas, o mês tem de ser o mesmo. Vazia, a competência é o dia da emissão."
        ),
        examples=["2026-11-28"],
    )
    tomador_documento: DocumentoDoTomador | None = None
    tomador_nome: str | None = Field(default=None, max_length=200)
    tomador_email: EmailStr | None = None
    referencia_externa: str | None = Field(
        default=None,
        max_length=255,
        description="Id no sistema de origem (venda no DZ23, atendimento no Brizu).",
    )
    origem: OrigemFatura = OrigemFatura.API
    ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO
    municipio_ibge: str | None = Field(
        default=None,
        pattern=r"^[0-9]{7}$",
        description=(
            "Município de incidência (7 dígitos). Obrigatório quando o tenant tem "
            "configuração fiscal para mais de um município no mesmo ambiente: a nota "
            "não escolhe município por conta própria."
        ),
    )
    prestador_cnpj: Cnpj | None = Field(
        default=None,
        description=(
            "CNPJ do estabelecimento prestador. Obrigatório quando o tenant tem mais de uma filial configurada no "
            "mesmo município e ambiente"
        ),
    )

    @model_validator(mode="after")
    def _competencia_do_mesmo_mes(self) -> Self:
        conferir_mes(self.competencia, self.data_competencia)
        return self

    def desconto(self) -> Decimal:
        """O desconto que a fatura registra; este contrato não tem o campo."""
        return Decimal(0)

    @field_validator("referencia_externa")
    @classmethod
    def _referencia_nao_vazia(cls, valor: str | None) -> str | None:
        if valor is not None and not valor.strip():
            return None
        return valor


class DocumentoOut(SobreDocumento):
    """Documento fiscal gerado."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tipo_documento: str
    ambiente: str
    chave: str | None = None
    emitido_em: datetime | None = None
    tem_xml_autorizado: bool = False


class EmissaoOut(SobreDocumento):
    """Resultado de uma emissão."""

    invoice_id: uuid.UUID
    status: StatusFatura
    valor: Decimal
    idempotency_key: str
    documento: DocumentoOut | None = None
    chave: str | None = None
    erro: str | None = None
    ja_existia: bool = Field(
        default=False, description="True quando a idempotency_key já tinha sido processada."
    )
    recusada_em: datetime | None = Field(
        default=None,
        description="Quando a autoridade recusou a nota; só em `rejected`, na consulta e na listagem.",
    )
    avisos: list[AvisoOut] = Field(
        default_factory=list,
        description=(
            "não impedem a emissão. `TRIBUTOS_APROXIMADOS_NAO_INFORMADOS`: NFS-e nacional de ME/EPP ou de não optante que saiu "
            "com os tributos aproximados (Lei 12.741/2012) em 0,00 porque o pedido não os informou"
        ),
    )


class SubstituicaoIn(GruposNt009In):
    """Substituição de NFS-e: o serviço da nota nova (a substituta) e o motivo da troca.

    Contrato único de `POST /v1/emissoes/{id}/substituicao`, para a NFS-e nacional e a municipal ABRASF 2.04: os
    campos de negócio e os grupos da DPS nacional são os de `EmissaoIn`; o ambiente, o município e o prestador são os
    da nota substituída. A substituta não herda grupo nenhum: a nota de obra repete `obra`.
    O domínio de `codigo_cancelamento` depende do leiaute da nota substituída e é conferido por ele.
    """

    model_config = ConfigDict(extra="forbid")

    valor: Decimal = Field(..., gt=0, max_digits=15, decimal_places=2)
    descricao: str = Field(..., min_length=1, max_length=2000)
    competencia: Competencia | None = Field(
        default=None,
        description=(
            "AAAA-MM. NFS-e nacional: a substituta mantém a competência da substituída (regras E0059 a E0064 do "
            "Anexo I); vazio usa a dela, e outro mês é recusado."
        ),
    )
    data_competencia: DataCompetencia | None = Field(
        default=None,
        description=(
            "AAAA-MM-DD. NFS-e nacional: só a data da substituída é aceita (a substituta já a mantém sem este campo). "
            "NFS-e municipal: a data da prestação, obrigatória quando `competencia` não é o mês da emissão."
        ),
    )
    tomador_documento: DocumentoDoTomador | None = None
    tomador_nome: str | None = Field(default=None, max_length=200)
    tomador_email: EmailStr | None = None
    referencia_externa: str | None = Field(default=None, max_length=255)
    codigo_cancelamento: str = Field(
        ...,
        pattern=r"^(0[1-5]|99|[1-5])$",
        description=(
            "NFS-e nacional: `cMotivo` da substituição (`TSCodJustSubst`): 01 desenquadramento do Simples "
            "Nacional, 02 enquadramento no Simples Nacional, 03 inclusão retroativa de imunidade/isenção, 04 "
            "exclusão retroativa de imunidade/isenção, 05 rejeição pelo tomador ou intermediário responsável pelo "
            "recolhimento, 99 outros. NFS-e municipal ABRASF 2.04: `tsCodigoCancelamentoNfse` de 1 a 5."
        ),
        examples=["99"],
    )
    motivo: str | None = Field(
        default=None,
        min_length=15,
        max_length=255,
        description="NFS-e nacional: `xMotivo` (15 a 255 caracteres), obrigatório com `codigo_cancelamento` 99.",
    )

    def desconto(self) -> Decimal:
        """O desconto que a fatura registra; este contrato não tem o campo."""
        return Decimal(0)

    @model_validator(mode="after")
    def _competencia_do_mesmo_mes(self) -> Self:
        conferir_mes(self.competencia, self.data_competencia)
        return self


class VinculoSubstituicaoOut(BaseModel):
    """As duas pontas de uma substituição, vistas de qualquer uma delas."""

    substitui_invoice_id: uuid.UUID | None = Field(
        default=None, description="Fatura da NFS-e que esta substituiu."
    )
    substitui_chave: str | None = None
    substituida_por_invoice_id: uuid.UUID | None = Field(
        default=None, description="Fatura da NFS-e que substituiu esta."
    )
    substituida_por_chave: str | None = None
    situacao: str | None = Field(
        default=None,
        description=(
            "`substituida`: o autorizador cancelou esta nota pela substituta; `a_confirmar`: a substituta existe, "
            "mas o cancelamento desta ainda não foi confirmado; `aguardando_autorizador`: a substituta ainda "
            "não tem desfecho."
        ),
    )


class EmissaoDetalheOut(EmissaoOut):
    """Emissão com o XML autorizado, para conferência e download."""

    xml_autorizado: str | None = None
    substituicao: VinculoSubstituicaoOut | None = None


#: Itens por lote de RPS. Limite do produto, não do padrão (o XSD 2.04 aceita `QuantidadeRps` de até 4
#: dígitos): um desfecho ambíguo é resolvido com uma consulta por RPS, e o município pode ter limite menor.
LIMITE_RPS_POR_LOTE = 50


class ItemRpsIn(BaseModel):
    """Um serviço do lote. Mesmos campos de negócio de `EmissaoIn`; a chave, o ambiente e o município são do lote."""

    model_config = ConfigDict(extra="forbid")

    valor: Decimal = Field(..., gt=0, max_digits=15, decimal_places=2)
    descricao: str = Field(..., min_length=1, max_length=2000)
    competencia: Competencia | None = Field(
        default=None, description="AAAA-MM; vazio usa a data atual"
    )
    data_competencia: DataCompetencia | None = Field(
        default=None,
        description=(
            "AAAA-MM-DD: data da prestação do serviço, que vai na competência da nota (`dCompet` da DPS nacional ou "
            "`Competencia` do RPS municipal). Obrigatória quando `competencia` não é o mês da emissão (horário de "
            "Brasília); com as duas, o mês tem de ser o mesmo. Vazia, a competência é o dia da emissão."
        ),
        examples=["2026-11-28"],
    )
    tomador_documento: DocumentoDoTomador | None = None
    tomador_nome: str | None = Field(default=None, max_length=200)
    tomador_email: EmailStr | None = None
    referencia_externa: str | None = Field(default=None, max_length=255)

    def desconto(self) -> Decimal:
        """O desconto que a fatura registra; este contrato não tem o campo."""
        return Decimal(0)

    @model_validator(mode="after")
    def _competencia_do_mesmo_mes(self) -> Self:
        conferir_mes(self.competencia, self.data_competencia)
        return self


class LoteRpsIn(BaseModel):
    """Lote de RPS para `RecepcionarLoteRps` (ABRASF 2.04): um único erro rejeita o lote inteiro."""

    model_config = ConfigDict(extra="forbid")

    ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO
    municipio_ibge: str | None = Field(
        default=None,
        pattern=r"^[0-9]{7}$",
        description="Obrigatório quando o tenant tem configuração fiscal para mais de um município.",
    )
    itens: list[ItemRpsIn] = Field(..., min_length=1, max_length=LIMITE_RPS_POR_LOTE)
    sincrono: bool = Field(
        default=False,
        description=(
            "`RecepcionarLoteRpsSincrono`: as NFS-e voltam na própria chamada, sem protocolo para "
            "consultar. O padrão é o assíncrono (`RecepcionarLoteRps`)."
        ),
    )


class ItemLoteRpsOut(SobreDocumento):
    """Situação da fatura de um RPS do lote."""

    invoice_id: uuid.UUID
    rps_numero: int
    rps_serie: str
    status: StatusFatura
    chave: str | None = None
    erro: str | None = None


class LoteRpsOut(SobreDocumento):
    """Lote de RPS: o protocolo do município, a situação do lote e a de cada item."""

    id: uuid.UUID
    status: StatusLoteMunicipal
    municipio_ibge: str
    ambiente: AmbienteFiscal
    numero_lote: int
    protocolo: str | None = None
    situacao_municipio: str | None = Field(
        default=None,
        description="`tsSituacaoLoteRps`: 1 não recebido, 2 não processado, 3 com erro, 4 com sucesso",
    )
    mensagem: str | None = None
    itens: list[ItemLoteRpsOut]
    ja_existia: bool = Field(
        default=False, description="True quando a Idempotency-Key já tinha criado este lote."
    )


class NotaMunicipalOut(BaseModel):
    """Uma NFS-e municipal devolvida por consulta (leitura; nada é gravado)."""

    numero: str
    codigo_verificacao: str
    data_emissao: str
    cancelada: bool
    prestador: str | None = Field(default=None, description="CNPJ ou CPF do prestador da nota")
    rps_numero: int | None = None
    rps_serie: str | None = None


class MensagemMunicipioOut(BaseModel):
    codigo: str
    mensagem: str
    correcao: str | None = None


class ConsultaNfseOut(BaseModel):
    """Página de NFS-e (até 50) ou as mensagens do município quando ele não achou nada."""

    pagina: int | None = None
    notas: list[NotaMunicipalOut]
    mensagens: list[MensagemMunicipioOut]
