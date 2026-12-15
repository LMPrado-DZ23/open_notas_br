"""Contrato de entrada de cada serviço exposto pelas rotas genéricas do Integra Contador, e a reconciliação dele.

Um modelo por `idServico`, com o discriminador `servico` e os campos da tabela "Dados de Entrada" da página
oficial do serviço (arquivo de páginas `F-IC-DOC-PAGINAS-20261213`), com os nomes e tipos dela: o objeto vai à
Receita como veio, sem tradução que pudesse perder campo. O motor só recusa antes de gastar o que a própria
página de mensagens diz que o serviço recusaria (por exemplo `MSG_ISN_053` do regime).

As escritas (`/Declarar` e `/Emitir`) declaram também o `periodo` (o que trava junto e o que a confirmação
repete) e a `Reconciliacao`: a consulta que prova, depois de resposta perdida, o que a escrita criou.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any, ClassVar, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.integra_contador import catalogo
from app.integra_contador import servico as integra
from app.integra_contador.cliente import RecusaDefinitiva, Resposta

Cnpj = Annotated[str, StringConstraints(pattern=r"^[0-9A-Z]{12}[0-9]{2}$")]
Ni = Annotated[str, StringConstraints(pattern=r"^([0-9]{11}|[0-9A-Z]{12}[0-9]{2})$")]
Ano = Annotated[int, Field(ge=2000, le=2099)]
Uf = Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]
Tom = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}$")]
#: "Number" monetário: no máximo 2 casas (`EntradaIncorreta-DEFIS-MSG_0046`).
Valor = Annotated[Decimal, Field(decimal_places=2)]
Data8 = Annotated[int, Field(ge=19000101, le=20991231)]


def tipo_ni(numero: str) -> int:
    return 1 if len(numero) == 11 else 2


class _Pedido(BaseModel):
    """Base dos pedidos: `servico` é o discriminador; o resto é o `dados` oficial."""

    model_config = ConfigDict(extra="forbid")

    SERVICO: ClassVar[catalogo.Servico]

    def dados(self) -> dict[str, Any]:
        return self.model_dump(mode="python", exclude={"servico"}, exclude_none=True)


class _Escrita(_Pedido):
    #: `idServico` que travam juntos (mesmo contribuinte e período).
    GRUPO: ClassVar[tuple[str, ...]] = ()


# -- Procurações -------------------------------------------------------------------------------------------------


class ObterProcuracao(_Pedido):
    """`OBTERPROCURACAO41`: o outorgante é sempre o contribuinte do envelope (`AcessoNegado-PROCURACOES-40300`)."""

    SERVICO = catalogo.OBTER_PROCURACAO
    servico: Literal["OBTERPROCURACAO41"]
    outorgado: Ni = Field(description="CPF ou CNPJ do procurador (o autor do pedido)")

    def dados_para(self, contribuinte: str) -> dict[str, Any]:
        return {
            "outorgante": contribuinte,
            "tipoOutorgante": str(tipo_ni(contribuinte)),
            "outorgado": self.outorgado,
            "tipoOutorgado": str(tipo_ni(self.outorgado)),
        }


# -- Regime de apuração -------------------------------------------------------------------------------------------


class ConsultarAnosRegime(_Pedido):
    SERVICO = catalogo.CONSULTAR_ANOS_REGIME
    servico: Literal["CONSULTARANOSCALENDARIOS102"]


class ConsultarOpcaoRegime(_Pedido):
    SERVICO = catalogo.CONSULTAR_OPCAO_REGIME
    servico: Literal["CONSULTAROPCAOREGIME103"]
    anoCalendario: Ano


class ConsultarResolucaoRegime(_Pedido):
    SERVICO = catalogo.CONSULTAR_RESOLUCAO_REGIME
    servico: Literal["CONSULTARRESOLUCAO104"]
    anoCalendario: Ano


class EfetuarOpcaoRegime(_Escrita):
    """`EFETUAROPCAOREGIME101`: adesão anual ao regime de competência ou de caixa (ato com efeito fiscal)."""

    SERVICO = catalogo.EFETUAR_OPCAO_REGIME
    GRUPO = ("EFETUAROPCAOREGIME101",)
    servico: Literal["EFETUAROPCAOREGIME101"]
    anoOpcao: Ano
    tipoRegime: Literal[0, 1] = Field(description="0 = competência, 1 = caixa (dados_de_dominio)")
    descritivoRegime: Literal["COMPETENCIA", "CAIXA"]
    deAcordoResolucao: Literal[True] = Field(
        description="tem de ser true para a opção valer (MSG_ISN_051)"
    )

    @model_validator(mode="after")
    def _coerente(self) -> EfetuarOpcaoRegime:
        if ("CAIXA" if self.tipoRegime == 1 else "COMPETENCIA") != self.descritivoRegime:
            raise ValueError(
                "descritivoRegime não confere com tipoRegime (MSG_ISN_053): 0 = COMPETENCIA, 1 = CAIXA"
            )
        return self

    def periodo(self) -> str:
        return str(self.anoOpcao)


def _sem_registro(erro: RecusaDefinitiva, *codigos: str) -> bool:
    return any(c in m.codigo for m in erro.mensagens for c in codigos)


async def _indice_regime(chamada: integra.Chamada, ano: str) -> integra.Indice:
    """A opção do ano, identificada pelo `dataHoraOpcao`; "não foi encontrada opção" (`MSG_ISN_057`) é vazio."""
    try:
        resposta = await chamada(catalogo.CONSULTAR_OPCAO_REGIME, {"anoCalendario": int(ano)})
    except RecusaDefinitiva as erro:
        if _sem_registro(erro, "MSG_ISN_057"):
            return {"opcoes": []}
        raise
    numero = _data_hora_opcao(resposta.dados)
    return {"opcoes": [numero] if numero else []}


def _data_hora_opcao(dados: Any) -> str | None:
    return (
        str(dados["dataHoraOpcao"])
        if isinstance(dados, dict) and dados.get("dataHoraOpcao")
        else None
    )


# -- DEFIS ---------------------------------------------------------------------------------------------------------


class _Oficial(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SituacaoEspecial(_Oficial):
    tipoEvento: Literal[1, 2, 3, 4, 5]
    dataEvento: Data8


class ComercialExportadora(_Oficial):
    cnpjCompleto: Cnpj
    valor: Valor


class Socio(_Oficial):
    cpf: Annotated[str, StringConstraints(pattern=r"^[0-9]{11}$")]
    rendimentosIsentos: Valor
    rendimentosTributaveis: Valor
    participacaoCapitalSocial: Valor
    irRetidoFonte: Valor


class Doacao(_Oficial):
    cnpjBeneficiario: Cnpj
    tipoBeneficiario: Literal[1, 2, 3]
    formaDoacao: Literal[1, 2, 3, 4, 5, 6, 7]
    valor: Valor


class NaoOptanteDefis(_Oficial):
    administracaoTributaria: Literal[1, 2, 3, 4]
    uf: Uf
    codigoMunicipio: Tom
    numeroProcesso: Annotated[str, StringConstraints(max_length=20)]


class ValorPorUf(_Oficial):
    uf: Uf
    valor: Valor
    tipoOperacao: Literal[1, 2]


class ValorPorMunicipio(_Oficial):
    uf: Uf
    codMunicipio: Tom
    valor: Valor


class RateioRegimeEspecial(ValorPorMunicipio):
    numeroRegime: str


class RateioDecisaoJudicial(ValorPorMunicipio):
    identificacaoDecisao: str


class RateioOutros(ValorPorMunicipio):
    origemExigencia: str


class InformacaoOpcional(_Oficial):
    saidaTransferenciaMercadoria: Valor | None = None
    vendasRevendedorAmbulante: list[ValorPorMunicipio] | None = None
    preparosComercializacaoRefeicoes: list[ValorPorMunicipio] | None = None
    producoesRurais: list[ValorPorMunicipio] | None = None
    aquisicoesProdutoresRurais: list[ValorPorMunicipio] | None = None
    aquisicoesDispensadosInscricao: list[ValorPorMunicipio] | None = None
    autoInfracaoPago: Valor | None = None
    rateiosReceitaRegimeEspecial: list[RateioRegimeEspecial] | None = None
    rateiosDecisaoJudicial: list[RateioDecisaoJudicial] | None = None
    rateiosReceitaOutrosRateios: list[RateioOutros] | None = None


class MudancaOutroMunicipio(_Oficial):
    ufOrigem: Uf
    codigoMunicipioOrigem: Tom
    ufDestino: Uf
    codigoMunicipioDestino: Tom
    dataMudanca: Data8
    informacaoOpcional: InformacaoOpcional | None = None


class EstabelecimentoDefis(_Oficial):
    cnpjCompleto: Cnpj
    estoqueInicial: Valor
    estoqueFinal: Valor
    saldoCaixaInicial: Valor
    saldoCaixaFinal: Valor
    aquisicoesMercadoInterno: Valor
    importacoes: Valor
    totalEntradasPorTransferencia: Valor
    totalSaidasPorTransferencia: Valor
    totalDevolucoesVendas: Valor
    totalEntradas: Valor
    totalDevolucoesCompras: Valor
    totalDespesas: Valor
    operacoesInterestaduais: list[ValorPorUf] | None = None
    issRetidosFonte: list[ValorPorMunicipio] | None = None
    prestacoesServicoComunicacao: list[ValorPorMunicipio] | None = None
    mudancaOutroMunicipio: list[MudancaOutroMunicipio] | None = None
    prestacoesServicoTransporte: list[ValorPorMunicipio] | None = None
    informacaoOpcional: InformacaoOpcional | None = None


class EmpresaDefis(_Oficial):
    ganhoCapital: Valor
    qtdEmpregadoInicial: Annotated[int, Field(ge=0)]
    qtdEmpregadoFinal: Annotated[int, Field(ge=0)]
    lucroContabil: Valor
    receitaExportacaoDireta: Valor
    comerciaisExportadoras: list[ComercialExportadora] | None = None
    socios: Annotated[list[Socio], Field(min_length=1)]
    participacaoCotasTesouraria: Valor | None = None
    ganhoRendaVariavel: Valor
    doacoesCampanhaEleitoral: list[Doacao] | None = None
    estabelecimentos: Annotated[list[EstabelecimentoDefis], Field(min_length=1)]
    naoOptante: NaoOptanteDefis | None = None


class TransmitirDefis(_Escrita):
    """`TRANSDECLARACAO141`: a DEFIS do ano-calendário (regra a: declaração pendente do ano é apagada)."""

    SERVICO = catalogo.TRANSMITIR_DEFIS
    GRUPO = ("TRANSDECLARACAO141",)
    servico: Literal["TRANSDECLARACAO141"]
    ano: Ano
    situacaoEspecial: SituacaoEspecial | None = None
    inatividade: Literal[0, 1, 2] | None = Field(
        default=None, description="obrigatório só para ano-calendário anterior a 2025 (Regra)"
    )
    empresa: EmpresaDefis

    @model_validator(mode="after")
    def _inatividade(self) -> TransmitirDefis:
        if self.ano < 2025 and self.inatividade is None:
            raise ValueError("inatividade é obrigatória para ano-calendário anterior a 2025")
        return self

    def periodo(self) -> str:
        return str(self.ano)


class ConsultarDeclaracoesDefis(_Pedido):
    SERVICO = catalogo.CONSULTAR_DECLARACOES_DEFIS
    servico: Literal["CONSDECLARACAO142"]


class ConsultarUltimaDefis(_Pedido):
    SERVICO = catalogo.CONSULTAR_ULTIMA_DEFIS
    servico: Literal["CONSULTIMADECREC143"]
    ano: Ano


class ConsultarDefis(_Pedido):
    """O exemplo oficial manda `idDefis` como texto (`"000000002021002"`): como número, os zeros se perderiam."""

    SERVICO = catalogo.CONSULTAR_DEFIS
    servico: Literal["CONSDECREC144"]
    idDefis: Annotated[str, StringConstraints(pattern=r"^[0-9]{15}$")]


async def _indice_defis(chamada: integra.Chamada, ano: str) -> integra.Indice:
    try:
        resposta = await chamada(catalogo.CONSULTAR_DECLARACOES_DEFIS, {})
    except RecusaDefinitiva as erro:
        if _sem_registro(erro, "MSG_0044"):
            return {"declaracoes": []}
        raise
    lista = resposta.dados if isinstance(resposta.dados, list) else []
    return {
        "declaracoes": sorted(
            str(d["idDefis"]) for d in lista if str(d.get("anoCalendario")) == ano
        )
    }


async def _prova_defis(chamada: integra.Chamada, numero: str) -> Resposta:
    return await chamada(catalogo.CONSULTAR_DEFIS, {"idDefis": numero})


def _id_defis(dados: Any) -> str | None:
    return str(dados["idDefis"]) if isinstance(dados, dict) and dados.get("idDefis") else None


DEFIS: Final = integra.Reconciliacao(
    "declaracoes", "numero_declaracao", _indice_defis, _prova_defis, _id_defis
)


async def _prova_opcao(chamada: integra.Chamada, numero: str) -> Resposta:
    return await chamada(catalogo.CONSULTAR_OPCAO_REGIME, {"anoCalendario": int(numero[:4])})


REGIME: Final = integra.Reconciliacao(
    "opcoes", "numero_declaracao", _indice_regime, _prova_opcao, _data_hora_opcao
)

# -- registro ------------------------------------------------------------------------------------------------------

Consulta = Annotated[
    ObterProcuracao
    | ConsultarAnosRegime
    | ConsultarOpcaoRegime
    | ConsultarResolucaoRegime
    | ConsultarDeclaracoesDefis
    | ConsultarUltimaDefis
    | ConsultarDefis,
    Field(discriminator="servico"),
]
Transmissao = Annotated[
    EfetuarOpcaoRegime | TransmitirDefis,
    Field(discriminator="servico"),
]


#: Reconciliação de cada escrita, pelo `idServico` gravado na operação; ausente = sem consulta que prove.
RECONCILIACOES: Final[dict[str, integra.Reconciliacao]] = {
    "TRANSDECLARACAO11": integra.DECLARACAO_PGDASD,
    "GERARDAS12": integra.DAS_PGDASD,
    "GERARDASCOBRANCA17": integra.DAS_PGDASD,
    "GERARDASAVULSO19": integra.DAS_PGDASD,
    "EFETUAROPCAOREGIME101": REGIME,
    "TRANSDECLARACAO141": DEFIS,
}
#: Por que a operação não tem consulta que prove (o que a resposta da reconciliação explica a quem opera).
SEM_CONSULTA: Final[dict[str, str]] = {
    "GERARDASPROCESSO18": (
        "DAS de processo não tem consulta por período no Integra Contador: confira no Portal do Simples "
        "Nacional antes de pedir outro"
    ),
}

__all__ = [
    "RECONCILIACOES",
    "SEM_CONSULTA",
    "Consulta",
    "Transmissao",
    "tipo_ni",
]
