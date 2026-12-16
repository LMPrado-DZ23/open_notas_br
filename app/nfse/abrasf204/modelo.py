"""Entrada tipada das mensagens ABRASF 2.04.

Cada classe espelha um tipo complexo do XSD oficial (nome entre parênteses) e cada campo segue a ordem
da `xsd:sequence` correspondente. Os domínios dos enums vêm da `xsd:documentation` do próprio XSD — não
de memória. Restrição de tamanho, padrão e totalDigits **não** é repetida aqui: quem a aplica é a
validação XSD da mensagem montada (`esquema.validar`), para não haver duas fontes da mesma regra.

Grupos opcionais do XSD **fora** desta versão do driver (ficam fora da mensagem, nunca inventados):
`RpsSubstituido`, `Intermediario`, `ConstrucaoCivil`, `Evento`, `Deducao` e `EnderecoExterior`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import IntEnum


class TipoRps(IntEnum):
    """`tsTipoRps`: 1 RPS; 2 RPS Nota Fiscal Conjugada (Mista); 3 Cupom."""

    RPS = 1
    MISTA = 2
    CUPOM = 3


class StatusRps(IntEnum):
    """`tsStatusRps`: 1 Normal; 2 Cancelado."""

    NORMAL = 1
    CANCELADO = 2


class ExigibilidadeIss(IntEnum):
    """`tsExigibilidadeISS`."""

    EXIGIVEL = 1
    NAO_INCIDENCIA = 2
    ISENCAO = 3
    EXPORTACAO = 4
    IMUNIDADE = 5
    SUSPENSA_DECISAO_JUDICIAL = 6
    SUSPENSA_PROCESSO_ADMINISTRATIVO = 7


class RegimeEspecialTributacao(IntEnum):
    """`tsRegimeEspecialTributacao`."""

    MICROEMPRESA_MUNICIPAL = 1
    ESTIMATIVA = 2
    SOCIEDADE_PROFISSIONAIS = 3
    COOPERATIVA = 4
    MEI = 5
    ME_EPP = 6


class ResponsavelRetencao(IntEnum):
    """`tsResponsavelRetencao`: 1 Tomador; 2 Intermediário."""

    TOMADOR = 1
    INTERMEDIARIO = 2


class CodigoCancelamento(IntEnum):
    """`tsCodigoCancelamentoNfse`."""

    ERRO_NA_EMISSAO = 1
    SERVICO_NAO_PRESTADO = 2
    ERRO_DE_ASSINATURA = 3
    DUPLICIDADE_DA_NOTA = 4
    ERRO_DE_PROCESSAMENTO = 5


@dataclass(frozen=True, slots=True)
class CpfCnpj:
    """`tcCpfCnpj` (choice): exatamente um dos dois."""

    cnpj: str | None = None
    cpf: str | None = None


@dataclass(frozen=True, slots=True)
class IdentificacaoPessoa:
    """`tcIdentificacaoPessoaEmpresa`."""

    cpf_cnpj: CpfCnpj
    inscricao_municipal: str | None = None


@dataclass(frozen=True, slots=True)
class IdentificacaoRps:
    """`tcIdentificacaoRps`."""

    numero: int
    serie: str
    tipo: TipoRps = TipoRps.RPS


@dataclass(frozen=True, slots=True)
class Endereco:
    """`tcEndereco`."""

    endereco: str
    numero: str
    bairro: str
    codigo_municipio: str
    uf: str
    cep: str
    complemento: str | None = None


@dataclass(frozen=True, slots=True)
class Contato:
    """`tcContato` (choice): telefone com e-mail opcional, ou só e-mail."""

    telefone: str | None = None
    email: str | None = None


@dataclass(frozen=True, slots=True)
class Tomador:
    """`tcDadosTomador` (sem `EnderecoExterior` nesta versão)."""

    razao_social: str
    identificacao: IdentificacaoPessoa | None = None
    nif: str | None = None
    endereco: Endereco | None = None
    contato: Contato | None = None


@dataclass(frozen=True, slots=True)
class Valores:
    """`tcValoresDeclaracaoServico`. Dinheiro em `Decimal`, nunca `float`."""

    valor_servicos: Decimal
    valor_deducoes: Decimal | None = None
    valor_pis: Decimal | None = None
    valor_cofins: Decimal | None = None
    valor_inss: Decimal | None = None
    valor_ir: Decimal | None = None
    valor_csll: Decimal | None = None
    outras_retencoes: Decimal | None = None
    val_tot_tributos: Decimal | None = None
    valor_iss: Decimal | None = None
    aliquota: Decimal | None = None
    desconto_incondicionado: Decimal | None = None
    desconto_condicionado: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Servico:
    """`tcDadosServico`."""

    valores: Valores
    iss_retido: bool
    item_lista_servico: str
    discriminacao: str
    codigo_municipio: str
    exigibilidade_iss: ExigibilidadeIss
    responsavel_retencao: ResponsavelRetencao | None = None
    codigo_cnae: str | None = None
    codigo_tributacao_municipio: str | None = None
    codigo_nbs: str | None = None
    codigo_pais: str | None = None
    identif_nao_exigibilidade: str | None = None
    municipio_incidencia: str | None = None
    numero_processo: str | None = None


@dataclass(frozen=True, slots=True)
class Rps:
    """`tcInfDeclaracaoPrestacaoServico` com o grupo `Rps` (`tcInfRps`).

    `id_declaracao` vai no atributo `Id` (`tsIdTag`) e é o alvo da assinatura. O manual não fixa formato
    para esse valor; quem chama decide, e o driver não inventa um.
    """

    id_declaracao: str
    identificacao: IdentificacaoRps
    data_emissao: date
    competencia: date
    servico: Servico
    prestador: IdentificacaoPessoa
    optante_simples_nacional: bool
    incentivo_fiscal: bool
    status: StatusRps = StatusRps.NORMAL
    tomador: Tomador | None = None
    regime_especial_tributacao: RegimeEspecialTributacao | None = None
    informacoes_complementares: str | None = None


@dataclass(frozen=True, slots=True)
class Lote:
    """`tcLoteRps`. `id_lote` é o alvo da assinatura do lote."""

    id_lote: str
    numero_lote: int
    prestador: IdentificacaoPessoa
    rps: tuple[Rps, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class FiltroNfse:
    """Escolha (`xsd:choice`) de `ConsultarNfseServicoPrestado` e `ConsultarNfseServicoTomado`: exatamente uma."""

    numero_nfse: int | None = None
    #: `PeriodoEmissao`: data inicial e final (inclusive).
    emissao: tuple[date, date] | None = None
    #: `PeriodoCompetencia`: data inicial e final (inclusive).
    competencia: tuple[date, date] | None = None


@dataclass(frozen=True, slots=True)
class PedidoCancelamento:
    """`tcInfPedidoCancelamento` com `tcIdentificacaoNfse`. `id_pedido` é o alvo da assinatura."""

    id_pedido: str
    numero_nfse: int
    cpf_cnpj: CpfCnpj
    codigo_municipio: str
    codigo_cancelamento: CodigoCancelamento
    inscricao_municipal: str | None = None
