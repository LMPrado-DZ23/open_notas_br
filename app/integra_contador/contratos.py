"""Contrato de entrada de cada serviço exposto pelas rotas genéricas do Integra Contador, e a reconciliação dele.

Um modelo por `idServico`, com o discriminador `servico` e os campos da tabela "Dados de Entrada" da página
oficial do serviço (arquivo de páginas `F-IC-DOC-PAGINAS-20261213`), com os nomes e tipos dela: o objeto vai à
Receita como veio, sem tradução que pudesse perder campo. O motor só recusa antes de gastar o que a própria
página de mensagens diz que o serviço recusaria (por exemplo `MSG_ISN_053` do regime).

As escritas (`/Declarar` e `/Emitir`) declaram também o `periodo` (o que trava junto e o que a confirmação
repete) e a `Reconciliacao`: a consulta que prova, depois de resposta perdida, o que a escrita criou.
"""

from __future__ import annotations

import base64
from decimal import Decimal
from typing import Annotated, Any, ClassVar, Final, Literal, Self

from lxml import etree
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.core.catalogo_erros import CodigoErro
from app.core.xml_seguro import ler_xml_externo
from app.integra_contador import catalogo
from app.integra_contador import servico as integra
from app.integra_contador.cliente import Inacessivel, RecusaDefinitiva, Resposta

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

    def dados_para(self, contribuinte: str) -> dict[str, Any]:
        """O `dados` que vai à Receita; o serviço que repete o CNPJ do contribuinte no `dados` o põe aqui."""
        return self.dados()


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


DEFIS: Final = integra.Reconciliacao.de_periodo(
    "declaracoes", "numero_declaracao", _indice_defis, _prova_defis, _id_defis
)


async def _prova_opcao(chamada: integra.Chamada, numero: str) -> Resposta:
    return await chamada(catalogo.CONSULTAR_OPCAO_REGIME, {"anoCalendario": int(numero[:4])})


REGIME: Final = integra.Reconciliacao.de_periodo(
    "opcoes", "numero_declaracao", _indice_regime, _prova_opcao, _data_hora_opcao
)

# -- MEI: PGMEI, CCMEI e DASN-SIMEI ---------------------------------------------------------------------------------

Periodo = Annotated[str, StringConstraints(pattern=r"^20[0-9]{2}(0[1-9]|1[0-2])$")]
DataTexto = Annotated[str, StringConstraints(pattern=r"^20[0-9]{6}$")]
#: DASN-SIMEI: "Number (0 a 99999999.99)".
ValorDasn = Annotated[Decimal, Field(ge=0, le=Decimal("99999999.99"), decimal_places=2)]
GRUPO_DAS_MEI: Final = ("GERARDASPDF21", "GERARDASCODBARRA22")


class GerarDasMei(_Escrita):
    """`GERARDASPDF21`: DAS do MEI do período, em PDF (os dois tipos de DAS travam juntos no período)."""

    SERVICO = catalogo.GERAR_DAS_MEI
    GRUPO = GRUPO_DAS_MEI
    servico: Literal["GERARDASPDF21"]
    periodoApuracao: Periodo
    dataConsolidacao: DataTexto | None = None

    def periodo(self) -> str:
        return self.periodoApuracao


class GerarDasMeiCodigoBarras(_Escrita):
    """`GERARDASCODBARRA22`: o mesmo DAS, só com o código de barras."""

    SERVICO = catalogo.GERAR_DAS_MEI_CODIGO_BARRAS
    GRUPO = GRUPO_DAS_MEI
    servico: Literal["GERARDASCODBARRA22"]
    periodoApuracao: Periodo
    dataConsolidacao: DataTexto | None = None

    def periodo(self) -> str:
        return self.periodoApuracao


class Beneficio(_Oficial):
    periodoApuracao: Periodo
    indicadorBeneficio: bool


class AtualizarBeneficioMei(_Escrita):
    """`ATUBENEFICIO23`: registra benefício na apuração do PGMEI. O caminho é `/Emitir`, mas muda a apuração: é
    ato com efeito fiscal e vai pela transmissão, com confirmação."""

    SERVICO = catalogo.ATUALIZAR_BENEFICIO_MEI
    GRUPO = ("ATUBENEFICIO23",)
    servico: Literal["ATUBENEFICIO23"]
    anoCalendario: Ano
    infoBeneficio: Annotated[list[Beneficio], Field(min_length=1)]

    def periodo(self) -> str:
        return str(self.anoCalendario)


class ConsultarDividaAtivaMei(_Pedido):
    """`DIVIDAATIVA24`: a tabela e o exemplo mandam `anoCalendario` como texto."""

    SERVICO = catalogo.CONSULTAR_DIVIDA_ATIVA_MEI
    servico: Literal["DIVIDAATIVA24"]
    anoCalendario: Annotated[str, StringConstraints(pattern=r"^20[0-9]{2}$")]


class EmitirCcmei(_Escrita):
    """`EMITIRCCMEI121`: o PDF do Certificado da Condição de MEI; sem parâmetro."""

    SERVICO = catalogo.EMITIR_CCMEI
    GRUPO = ("EMITIRCCMEI121",)
    servico: Literal["EMITIRCCMEI121"]

    def periodo(self) -> None:
        return None


class ConsultarDadosCcmei(_Pedido):
    SERVICO = catalogo.CONSULTAR_DADOS_CCMEI
    servico: Literal["DADOSCCMEI122"]


class ConsultarSituacaoCcmei(_Pedido):
    """`CCMEISITCADASTRAL123`: o contribuinte é o **CPF** (`EntradaIncorreta-CCMEI-CRT-5010`)."""

    SERVICO = catalogo.CONSULTAR_SITUACAO_CCMEI
    servico: Literal["CCMEISITCADASTRAL123"]


class DeclaracaoDasn(_Oficial):
    valorReceitaComercio: ValorDasn
    valorReceitaServico: ValorDasn
    indicadorEmpregado: bool


class _ComCnpj(_Pedido):
    def dados_para(self, contribuinte: str) -> dict[str, Any]:
        return {"cnpjCompleto": contribuinte, **self.dados()}


class TransmitirDasnSimei(_ComCnpj, _Escrita):
    """`TRANSDECLARACAO151`: a DASN-SIMEI do ano; `cnpjCompleto` é o contribuinte do envelope.

    A página avisa que a funcionalidade "ainda não está disponível para contratação e pode sofrer alterações".
    """

    SERVICO = catalogo.TRANSMITIR_DASNSIMEI
    GRUPO = ("TRANSDECLARACAO151",)
    servico: Literal["TRANSDECLARACAO151"]
    anoCalendario: Ano
    declaracao: DeclaracaoDasn

    def periodo(self) -> str:
        return str(self.anoCalendario)


class ConsultarDasnSimei(_ComCnpj):
    SERVICO = catalogo.CONSULTAR_DASNSIMEI
    servico: Literal["CONSULTIMADECREC152"]
    anoCalendario: Ano


class GerarDasExcesso(_ComCnpj, _Escrita):
    """`GERARDASEXCESSO153`: DAS de excesso de receita da última DASN-SIMEI do ano (estouro de até 20%)."""

    SERVICO = catalogo.GERAR_DAS_EXCESSO
    GRUPO = ("GERARDASEXCESSO153",)
    servico: Literal["GERARDASEXCESSO153"]
    anoCalendario: Ano

    def periodo(self) -> str:
        return str(self.anoCalendario)


async def _indice_dasn(chamada: integra.Chamada, ano: str) -> integra.Indice:
    resposta = await chamada(
        catalogo.CONSULTAR_DASNSIMEI,
        {"cnpjCompleto": chamada.contribuinte.numero, "anoCalendario": int(ano)},
    )
    lista = resposta.dados if isinstance(resposta.dados, list) else [resposta.dados]
    return {
        "declaracoes": sorted(
            str(d["idDeclaracao"]) for d in lista if isinstance(d, dict) and d.get("idDeclaracao")
        )
    }


async def _prova_dasn(chamada: integra.Chamada, numero: str) -> Resposta:
    # `idDeclaracao` é AAAAAAAAYYYYSSS: o ano está nas posições 9 a 12.
    return await chamada(
        catalogo.CONSULTAR_DASNSIMEI,
        {"cnpjCompleto": chamada.contribuinte.numero, "anoCalendario": int(numero[8:12])},
    )


def _id_declaracao_dasn(dados: Any) -> str | None:
    return (
        str(dados["idDeclaracao"])
        if isinstance(dados, dict) and dados.get("idDeclaracao")
        else None
    )


DASNSIMEI: Final = integra.Reconciliacao.de_periodo(
    "declaracoes", "numero_declaracao", _indice_dasn, _prova_dasn, _id_declaracao_dasn
)

# -- Pagamentos (PAGTOWEB) -------------------------------------------------------------------------------------------

DataIso = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
NumeroDocumento = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,17}$")]


class IntervaloData(_Oficial):
    dataInicial: DataIso | None = None
    dataFinal: DataIso | None = None


class IntervaloValor(_Oficial):
    valorInicial: Decimal | None = None
    valorFinal: Decimal | None = None


class _FiltroPagamentos(_Pedido):
    """`ParametroContaConsultaDocumentoIC`: os filtros podem ser combinados; o contribuinte é o do envelope."""

    numeroDocumentoLista: list[NumeroDocumento] | None = None
    codigoReceitaLista: list[Annotated[str, StringConstraints(pattern=r"^[0-9]{1,4}$")]] | None = (
        None
    )
    intervaloDataArrecadacao: IntervaloData | None = None
    intervaloValorTotalDocumento: IntervaloValor | None = None
    codigoTipoDocumentoLista: list[Annotated[int, Field(ge=0, le=99)]] | None = None


class ConsultarPagamentos(_FiltroPagamentos):
    """`PAGAMENTOS71`: documentos de arrecadação pagos, paginados (`tamanhoDaPagina` até 100)."""

    SERVICO = catalogo.CONSULTAR_PAGAMENTOS
    servico: Literal["PAGAMENTOS71"]
    tamanhoDaPagina: Annotated[int, Field(ge=1, le=100)]
    primeiroDaPagina: Annotated[int, Field(ge=0)]


class ContarPagamentos(_FiltroPagamentos):
    SERVICO = catalogo.CONTAR_PAGAMENTOS
    servico: Literal["CONTACONSDOCARRPG73"]


class EmitirComprovante(_Escrita):
    """`COMPARRECADACAO72`: o comprovante de arrecadação em PDF de um documento pago."""

    SERVICO = catalogo.EMITIR_COMPROVANTE
    GRUPO = ("COMPARRECADACAO72",)
    servico: Literal["COMPARRECADACAO72"]
    numeroDocumento: NumeroDocumento

    def periodo(self) -> None:
        return None


# -- Sicalc ---------------------------------------------------------------------------------------------------------

DataHoraIso = Annotated[
    str, StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}$")
]
Digitos = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,20}$")]


class ConsultarReceitaSicalc(_Pedido):
    """`CONSULTAAPOIORECEITAS52` (`/Apoiar`, não bilhetado): o que a receita exige no DARF."""

    SERVICO = catalogo.CONSULTAR_RECEITA_SICALC
    servico: Literal["CONSULTAAPOIORECEITAS52"]
    codigoReceita: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,4}$")]


class _Darf(_Escrita):
    """Campos de entrada de `CONSOLIDARGERARDARF51` e `GERARDARFCODBARRA53` (tabela "Dados de entrada").

    Os códigos vão como texto, como nos exemplos oficiais (`"codigoReceita": "0190"`): como número, o zero à
    esquerda se perderia. `cota` e `vencimento` são mutuamente excludentes (regra da página).
    """

    GRUPO: ClassVar[tuple[str, ...]] = ("CONSOLIDARGERARDARF51", "GERARDARFCODBARRA53")
    uf: Uf | None = None
    municipio: Tom | None = None
    codigoReceita: Annotated[str, StringConstraints(pattern=r"^[0-9]{4}$")]
    codigoReceitaExtensao: Annotated[str, StringConstraints(pattern=r"^[0-9]{2}$")]
    numeroReferencia: Digitos | None = None
    tipoPA: Literal["AN", "TR", "ME", "QZ", "DC", "SM", "DI"] | None = None
    dataPA: Annotated[str, StringConstraints(min_length=4, max_length=10)]
    vencimento: DataHoraIso | None = None
    cota: Digitos | None = None
    valorImposto: Valor
    valorMulta: Valor | None = None
    valorJuros: Valor | None = None
    ganhoCapital: bool | None = None
    dataAlienacao: DataHoraIso | None = None
    dataConsolidacao: DataHoraIso
    observacao: Annotated[str, StringConstraints(max_length=200)] | None = None
    cno: Digitos | None = None
    cnpjPrestador: Cnpj | None = None

    @model_validator(mode="after")
    def _cota_ou_vencimento(self) -> _Darf:
        if self.cota is not None and self.vencimento is not None:
            raise ValueError(
                "cota e vencimento são mutuamente excludentes (regra da página do Sicalc)"
            )
        return self

    def periodo(self) -> None:
        # O `dataPA` tem formato por tipo de PA (até dd/mm/aaaa) e não identifica o débito sozinho: sem período, um
        # DARF sem desfecho trava os outros DARFs do contribuinte até a decisão de quem opera.
        return None


class GerarDarf(_Darf):
    """`CONSOLIDARGERARDARF51`: consolida (multa e juros) e devolve o DARF em PDF."""

    SERVICO = catalogo.GERAR_DARF
    servico: Literal["CONSOLIDARGERARDARF51"]


class GerarDarfCodigoBarras(_Darf):
    """`GERARDARFCODBARRA53`: o mesmo cálculo, só com o código de barras (e Pix, se a receita permitir)."""

    SERVICO = catalogo.GERAR_DARF_CODIGO_BARRAS
    servico: Literal["GERARDARFCODBARRA53"]


# -- Situação fiscal (SITFIS) -------------------------------------------------------------------------------------


class SolicitarProtocoloSitfis(_Pedido):
    """`SOLICITARPROTOCOLO91` (`/Apoiar`): o `dados` vai vazio; o protocolo vale só no dia."""

    SERVICO = catalogo.SOLICITAR_PROTOCOLO_SITFIS
    servico: Literal["SOLICITARPROTOCOLO91"]


class EmitirRelatorioSitfis(_Pedido):
    """`RELATORIOSITFIS92`: o relatório do protocolo. Sem efeito na Receita (o mesmo protocolo devolve o mesmo
    relatório): vai pela consulta; 202 e 204 dizem para esperar `tempoEspera`."""

    SERVICO = catalogo.EMITIR_RELATORIO_SITFIS
    servico: Literal["RELATORIOSITFIS92"]
    protocoloRelatorio: Annotated[str, StringConstraints(min_length=1, max_length=4000)]


# -- Caixa Postal e DTE -----------------------------------------------------------------------------------------

#: Ponteiro de página: `Number(14)` na tabela, `Number(24)` desde 05/09/2026 (changelog 1.0.3); o exemplo o manda como
#: texto de 24 zeros, e zero à esquerda é parte do ponteiro.
PonteiroPagina = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,24}$")]
#: `isn`: `Number(10)` na tabela, texto com zeros à esquerda nos exemplos (`"0000082838"`).
Isn = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,10}$")]


class ListarMensagens(_Pedido):
    """`MSGCONTRIBUINTE61`: página de até 50 mensagens da Caixa Postal.

    A tabela dá `statusLeitura`, `indicadorPagina` e `indicadorFavorito` como `Number` (os exemplos mandam texto): vão
    como número. O `cnpjReferencia` e o ponteiro mantêm os zeros como texto. Página não-inicial exige o ponteiro
    (regra da tabela).
    """

    SERVICO = catalogo.LISTAR_MENSAGENS
    servico: Literal["MSGCONTRIBUINTE61"]
    cnpjReferencia: Cnpj | None = Field(
        default=None, description="filtro; só para contribuinte pessoa jurídica"
    )
    statusLeitura: Literal[0, 1, 2] = Field(description="0 = não se aplica, 1 = lida, 2 = não lida")
    indicadorFavorito: Literal[0, 1] | None = Field(
        default=None, description="0 = não favorita, 1 = favorita"
    )
    indicadorPagina: Literal[0, 1] = Field(description="0 = página inicial, 1 = não-inicial")
    ponteiroPagina: PonteiroPagina | None = None

    @model_validator(mode="after")
    def _ponteiro(self) -> ListarMensagens:
        if self.indicadorPagina == 1 and self.ponteiroPagina is None:
            raise ValueError("ponteiroPagina é obrigatório para página não-inicial")
        return self


class DetalharMensagem(_Pedido):
    """`MSGDETALHAMENTO62`: a execução **registra a ciência da intimação** (art. 23, § 2º, III, do Decreto
    70.235/1972, aviso da página): a rota grava na trilha quem a pediu."""

    SERVICO = catalogo.DETALHAR_MENSAGEM
    servico: Literal["MSGDETALHAMENTO62"]
    isn: Isn
    confirmar_ciencia: bool = Field(
        default=False,
        description=(
            "EFEITO LEGAL: executar este serviço registra a ciência da intimação do contribuinte na Receita "
            "(art. 23, § 2º, III, do Decreto 70.235/1972) e abre prazo. Tem de ser `true`; sem isso o pedido é "
            "recusado antes de qualquer chamada. Não vai à Receita."
        ),
    )

    def dados(self) -> dict[str, Any]:
        return {"isn": self.isn}


class IndicadorNovasMensagens(_Pedido):
    """`INNOVAMSG63` (`/Monitorar`, não bilhetado): `dados` vazio."""

    SERVICO = catalogo.INDICADOR_NOVAS_MENSAGENS
    servico: Literal["INNOVAMSG63"]


class QuantidadeMensagens(_Pedido):
    """`QTQMSG64`: `dados` vazio; a consulta é do contribuinte do envelope."""

    SERVICO = catalogo.QUANTIDADE_MENSAGENS
    servico: Literal["QTQMSG64"]


class AnexosMensagem(_Pedido):
    """`ANEXOSMSG65`: só para mensagem com ciência registrada (`EntradaIncorreta-CAIXAPOSTAL-0E`)."""

    SERVICO = catalogo.ANEXOS_MENSAGEM
    servico: Literal["ANEXOSMSG65"]
    isn: Isn


class UrlAnexo(_Pedido):
    """`URLANEXOMSG66`: a URL devolvida vale 5 minutos e dá acesso sem autenticação: é dado sensível, devolvida ao
    chamador e nunca gravada pelo motor."""

    SERVICO = catalogo.URL_ANEXO
    servico: Literal["URLANEXOMSG66"]
    chave: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    idVersao: Annotated[str, StringConstraints(min_length=1, max_length=64)]


class ConsultarDte(_Pedido):
    """`CONSULTASITUACAODTE111`: `dados` vazio; só contribuinte PJ (a página do sistema)."""

    SERVICO = catalogo.CONSULTAR_DTE
    servico: Literal["CONSULTASITUACAODTE111"]


# -- DCTFWeb ----------------------------------------------------------------------------------------------------

#: `dados_de_dominio` da DCTFWeb (Domínio Categoria): a página aceita o nome ou o número ("String ou Number") e o
#: objeto vai à Receita como veio.
CATEGORIAS_DCTFWEB: Final = {
    "GERAL_MENSAL": 40,
    "GERAL_13o_SALARIO": 41,
    "AFERICAO": 44,
    "ESPETACULO_DESPORTIVO": 45,
    "RECLAMATORIA_TRABALHISTA": 46,
    "PF_MENSAL": 50,
    "PF_13o_SALARIO": 51,
}
CategoriaDctfweb = Literal[
    40,
    41,
    44,
    45,
    46,
    50,
    51,
    "GERAL_MENSAL",
    "GERAL_13o_SALARIO",
    "AFERICAO",
    "ESPETACULO_DESPORTIVO",
    "RECLAMATORIA_TRABALHISTA",
    "PF_MENSAL",
    "PF_13o_SALARIO",
]
#: 13º salário (41 e 51): sem `mesPA` ("SIM. Exceto categoria 41 ou 51").
SEM_MES_DCTFWEB: Final = (41, 51)
AnoPa = Annotated[str, StringConstraints(pattern=r"^20[0-9]{2}$")]
MesPa = Annotated[str, StringConstraints(pattern=r"^(0[1-9]|1[0-2])$")]
DiaPa = Annotated[str, StringConstraints(pattern=r"^(0[1-9]|[12][0-9]|3[01])$")]
#: `idsSistemaOrigem` (`dados_de_dominio`): eSocial 1, Sero 5, Reinf CP 6, Reinf RET 7, MIT 8.
SistemaOrigem = Literal[1, 5, 6, 7, 8]


def codigo_categoria(categoria: str | int) -> int:
    return CATEGORIAS_DCTFWEB[categoria] if isinstance(categoria, str) else categoria


def _periodo_dctfweb(ano: str, mes: str | None) -> str:
    return f"{ano}{mes}" if mes else ano


class _ReferenciaDctfweb(_Pedido):
    """Campos que identificam a declaração em todos os serviços da DCTFWeb (tabela "Dados de Entrada")."""

    categoria: CategoriaDctfweb
    anoPA: AnoPa
    mesPA: MesPa | None = None
    diaPA: DiaPa | None = Field(default=None, description="só categoria 45")
    numProcReclamatoria: Annotated[str, StringConstraints(min_length=1)] | None = Field(
        default=None, description="só categoria 46"
    )

    @model_validator(mode="after")
    def _regras_da_categoria(self) -> Self:
        codigo = codigo_categoria(self.categoria)
        if codigo not in SEM_MES_DCTFWEB and self.mesPA is None:
            raise ValueError("mesPA é obrigatório, exceto nas categorias 41 e 51 (13º salário)")
        if self.diaPA is not None and codigo != 45:
            raise ValueError("diaPA só existe na categoria 45 (ESPETACULO_DESPORTIVO)")
        if self.numProcReclamatoria is not None and codigo != 46:
            raise ValueError(
                "numProcReclamatoria só existe na categoria 46 (RECLAMATORIA_TRABALHISTA)"
            )
        return self


class _ObraDctfweb(_ReferenciaDctfweb):
    cnoAfericao: Annotated[int, Field(ge=1)] | None = Field(
        default=None, description="número da obra; só categoria 44"
    )

    @model_validator(mode="after")
    def _so_afericao(self) -> Self:
        if self.cnoAfericao is not None and codigo_categoria(self.categoria) != 44:
            raise ValueError("cnoAfericao só existe na categoria 44 (AFERICAO)")
        return self


class _ReciboDctfweb(_ObraDctfweb):
    numeroReciboEntrega: Annotated[int, Field(ge=1)] | None = Field(
        default=None,
        description="sem ele, o serviço age sobre a declaração mais recente; com a mais recente em andamento, "
        "ele é obrigatório na prática (MG10)",
    )


class ConsultarReciboDctfweb(_ReciboDctfweb):
    """`CONSRECIBO32`: recibo (PDF) de uma declaração transmitida."""

    SERVICO = catalogo.CONSULTAR_RECIBO_DCTFWEB
    servico: Literal["CONSRECIBO32"]


class ConsultarDeclaracaoCompletaDctfweb(_ReciboDctfweb):
    SERVICO = catalogo.CONSULTAR_DECLARACAO_COMPLETA_DCTFWEB
    servico: Literal["CONSDECCOMPLETA33"]


class ConsultarXmlDctfweb(_ReciboDctfweb):
    """`CONSXMLDECLARACAO38`: o XML de declaração ATIVA (assinado) ou a minuta da EM ANDAMENTO, para assinar e
    transmitir pelo `TRANSDECLARACAO310`. Não muda a situação fiscal; a Receita guarda a minuta gerada para conferir
    a assinatura depois (`TRANS07`)."""

    SERVICO = catalogo.CONSULTAR_XML_DCTFWEB
    servico: Literal["CONSXMLDECLARACAO38"]


class GerarGuiaDctfweb(_ReciboDctfweb, _Escrita):
    """`GERARGUIA31`: guia (DARF) da declaração ATIVA. Os dois serviços de guia da DCTFWeb travam juntos no período."""

    SERVICO = catalogo.GERAR_GUIA_DCTFWEB
    GRUPO = ("GERARGUIA31", "GERARGUIAANDAMENTO313")
    servico: Literal["GERARGUIA31"]
    DataAcolhimentoProposta: Data8 | None = Field(
        default=None,
        description="dia útil do mês corrente, maior ou igual a hoje (AAAAMMDD, inteiro); o nome tem D maiúsculo "
        "na tabela da página",
    )
    idsSistemaOrigem: Annotated[list[SistemaOrigem], Field(min_length=1)] | None = None

    def periodo(self) -> str:
        return _periodo_dctfweb(self.anoPA, self.mesPA)


class GerarGuiaAndamentoDctfweb(_ObraDctfweb, _Escrita):
    """`GERARGUIAANDAMENTO313`: guia da declaração EM ANDAMENTO (sem `numeroReciboEntrega` na tabela)."""

    SERVICO = catalogo.GERAR_GUIA_ANDAMENTO_DCTFWEB
    GRUPO = ("GERARGUIA31", "GERARGUIAANDAMENTO313")
    servico: Literal["GERARGUIAANDAMENTO313"]
    idsSistemaOrigem: Annotated[list[SistemaOrigem], Field(min_length=1)] | None = None

    def periodo(self) -> str:
        return _periodo_dctfweb(self.anoPA, self.mesPA)


class TransmitirDctfweb(_ReferenciaDctfweb, _Escrita):
    """`TRANSDECLARACAO310`: transmite a declaração EM ANDAMENTO a partir do XML do `CONSXMLDECLARACAO38`, assinado
    por quem pede (certificado do `autorPedidoDados`). O motor não assina nem altera: só confere que o XML é bem
    formado, sem DTD, com `ConteudoDeclaracao` e `Signature` (a Receita rejeita sem eles) e o envia como veio.

    Fora desta rota, por ora: a categoria 44 (a tabela do serviço não traz `cnoAfericao` nem exemplo) e as de pessoa
    física, 50 e 51 (a rota de transmissão só aceita contribuinte CNPJ).
    """

    SERVICO = catalogo.TRANSMITIR_DCTFWEB
    GRUPO = ("TRANSDECLARACAO310",)
    servico: Literal["TRANSDECLARACAO310"]
    xmlAssinadoBase64: str = Field(
        description="XML da `CONSXMLDECLARACAO38`, assinado (xmldsig envelopada, SHA-256, elemento ConteudoDeclaracao), em base64"
    )

    @field_validator("xmlAssinadoBase64")
    @classmethod
    def _xml_assinado(cls, valor: str) -> str:
        try:
            raiz = ler_xml_externo(base64.b64decode(valor, validate=True))
        except (ValueError, etree.XMLSyntaxError) as exc:
            raise ValueError(
                "xmlAssinadoBase64 não é base64 de um XML bem formado e sem DTD"
            ) from exc
        nomes = {e.tag.rsplit("}", 1)[-1] for e in raiz.iter() if isinstance(e.tag, str)}
        if not {"ConteudoDeclaracao", "Signature"} <= nomes:
            raise ValueError(
                "o XML assinado precisa de ConteudoDeclaracao e Signature (TRANS02, TRANS17)"
            )
        return valor

    @model_validator(mode="after")
    def _categorias_desta_rota(self) -> Self:
        if codigo_categoria(self.categoria) not in (40, 41, 45, 46):
            raise ValueError("categorias aceitas na transmissão: 40, 41, 45 e 46")
        return self

    def periodo(self) -> str:
        return _periodo_dctfweb(self.anoPA, self.mesPA)


#: A Receita só reconhece a declaração mais recente como ativa quando ela foi transmitida: "EM ANDAMENTO" responde
#: `MG10` ao recibo sem número, e sem declaração ativa, `MG08` ou `RELAT00` (página de mensagens da DCTFWeb).
_SEM_DECLARACAO_ATIVA: Final = ("MG08", "MG10", "RELAT00")
_CAMPOS_DA_REFERENCIA: Final = (
    "categoria",
    "anoPA",
    "mesPA",
    "diaPA",
    "numProcReclamatoria",
)


async def _recibo_da_mais_recente(
    chamada: integra.Chamada, pedido: dict[str, Any]
) -> Resposta | None:
    dados: dict[str, Any] = {c: pedido[c] for c in _CAMPOS_DA_REFERENCIA if c in pedido}
    try:
        resposta = await chamada(catalogo.CONSULTAR_RECIBO_DCTFWEB, dados)
    except RecusaDefinitiva as erro:
        if _sem_registro(erro, *_SEM_DECLARACAO_ATIVA):
            return None
        raise
    ativa = isinstance(resposta.dados, dict) and bool(resposta.dados.get("PDFByteArrayBase64"))
    return resposta if ativa else None


async def _indice_dctfweb(
    chamada: integra.Chamada, _periodo: str, pedido: dict[str, Any]
) -> integra.Indice:
    """A declaração mais recente da referência, ativa (transmitida) ou não. Quando a Receita já entrega o recibo
    sem `numeroReciboEntrega`, a mais recente é ATIVA: a transmissão aconteceu."""
    return {"declaracoes": ["ATIVA"] if await _recibo_da_mais_recente(chamada, pedido) else []}


async def _prova_dctfweb(
    chamada: integra.Chamada, _numero: str, pedido: dict[str, Any]
) -> Resposta:
    recibo = await _recibo_da_mais_recente(chamada, pedido)
    if recibo is None:
        # O índice achou a declaração ativa e, na leitura da prova, ela não aparece mais: sem prova agora.
        raise Inacessivel(
            CodigoErro.INTEGRA_CONTADOR_INACESSIVEL,
            "DCTFWEB.CONSRECIBO32: a declaração deixou de aparecer como ativa entre o índice e a prova",
        )
    return recibo


def _numero_recibo(dados: Any) -> str | None:
    return (
        str(dados["NumeroRecibo"])
        if isinstance(dados, dict) and dados.get("NumeroRecibo")
        else None
    )


DCTFWEB: Final = integra.Reconciliacao(
    "declaracoes", "numero_declaracao", _indice_dctfweb, _prova_dctfweb, _numero_recibo
)


# -- MIT --------------------------------------------------------------------------------------------------------

Mes = Annotated[int, Field(ge=1, le=12)]
#: Débitos agrupados por tributo, na ordem em que a página os apresenta ("devem ser informados na ordem").
GRUPOS_DE_DEBITO_MIT: Final = (
    "Irpj",
    "Csll",
    "Irrf",
    "Ipi",
    "Iof",
    "PisPasep",
    "Cofins",
    "ContribuicoesDiversas",
    "Cpss",
    "RetPagamentoUnificado",
)
#: Quando a página restringe o grupo pela qualificação da PJ e pela forma de tributação do lucro (7 = Simples):
#: `(qualificacao, tributacao) -> pode existir`. Os demais grupos só dependem de `Debitos` existir.
_GRUPO_PERMITIDO: Final[dict[str, Any]] = {
    "Irpj": lambda q, t: q != 11,
    "Csll": lambda q, t: q != 11 and t != 7,
    "Irrf": lambda q, t: q not in (9, 11) and t != 7,
    "Ipi": lambda q, t: q not in (2, 3, 4, 5, 6) and t != 7,
    "Cpss": lambda q, t: q in (2, 9, 11, 12) and t != 7,
    "RetPagamentoUnificado": lambda q, t: q in (1, 7, 10, 12) and t != 7,
}
CODIGO_DEBITO_OURO: Final = "402802"


class PeriodoApuracaoMit(_Oficial):
    MesApuracao: Mes
    AnoApuracao: Ano


class EventoEspecialMit(_Oficial):
    IdEvento: Annotated[int, Field(ge=1, le=5)]
    DiaEvento: Annotated[int, Field(ge=1, le=31)]
    TipoEvento: Literal[1, 2, 3, 4, 5, 6]


class TelefoneMit(_Oficial):
    Ddd: Annotated[str, StringConstraints(pattern=r"^[0-9]{2}$")]
    NumTelefone: Annotated[str, StringConstraints(pattern=r"^[0-9]{8,9}$")]


class RegistroCrcMit(_Oficial):
    UfRegistro: Uf
    NumRegistro: Annotated[str, StringConstraints(pattern=r"^[0-9A-Z]{6,11}$")]


class ResponsavelMit(_Oficial):
    CpfResponsavel: Annotated[str, StringConstraints(pattern=r"^[0-9]{11}$")]
    TelResponsavel: TelefoneMit | None = None
    EmailResponsavel: Annotated[str, StringConstraints(min_length=1, max_length=60)] | None = None
    RegistroCrc: RegistroCrcMit | None = None


class DadosIniciaisMit(_Oficial):
    SemMovimento: bool
    QualificacaoPj: Annotated[int, Field(ge=1, le=12)]
    TributacaoLucro: Annotated[int, Field(ge=1, le=7)] | None = None
    VariacoesMonetarias: Annotated[int, Field(ge=1, le=3)] | None = None
    RegimePisCofins: Annotated[int, Field(ge=1, le=4)] | None = None
    ResponsavelApuracao: ResponsavelMit


class DebitoMit(_Oficial):
    IdDebito: Annotated[int, Field(ge=1)]
    IdEventoDebito: Annotated[int, Field(ge=1, le=5)] | None = None
    CodigoDebito: Annotated[str, StringConstraints(pattern=r"^[0-9]{6}$")]
    PaDebito: Annotated[int, Field(ge=1, le=31)] | None = None
    AnoPostergado: Ano | None = None
    TrimPostergado: Annotated[int, Field(ge=1, le=4)] | None = None
    AnoDebito: Ano | None = None
    CnpjEstabelecimento: Annotated[str, StringConstraints(pattern=r"^[0-9]{6}$")] | None = None
    CnpjIncorporacao: (
        Annotated[str, StringConstraints(pattern=r"^([0-9]{6}|[0-9]{14})$")] | None
    ) = None
    CnpjScp: Annotated[str, StringConstraints(pattern=r"^[0-9]{14}$")] | None = None
    CodigoMunicipioOuro: Annotated[str, StringConstraints(pattern=r"^[0-9]{7}$")] | None = None
    ValorDebito: Valor

    @model_validator(mode="after")
    def _ouro(self) -> Self:
        if self.CodigoDebito == CODIGO_DEBITO_OURO and self.CodigoMunicipioOuro is None:
            raise ValueError("CodigoMunicipioOuro é obrigatório para o CodigoDebito 402802")
        return self


class GrupoDebitosMit(_Oficial):
    ListaDebitos: Annotated[list[DebitoMit], Field(min_length=1)] | None = None
    ListaDebitosAposEvento: Annotated[list[DebitoMit], Field(min_length=1)] | None = None

    @model_validator(mode="after")
    def _alguma_lista(self) -> Self:
        if self.ListaDebitos is None and self.ListaDebitosAposEvento is None:
            raise ValueError("ListaDebitos é obrigatória, salvo se houver ListaDebitosAposEvento")
        return self

    def debitos(self) -> list[DebitoMit]:
        return [*(self.ListaDebitos or []), *(self.ListaDebitosAposEvento or [])]


class DebitosMit(_Oficial):
    BalancoLucroReal: bool | None = None
    Irpj: GrupoDebitosMit | None = None
    Csll: GrupoDebitosMit | None = None
    Irrf: GrupoDebitosMit | None = None
    Ipi: GrupoDebitosMit | None = None
    Iof: GrupoDebitosMit | None = None
    PisPasep: GrupoDebitosMit | None = None
    Cofins: GrupoDebitosMit | None = None
    ContribuicoesDiversas: GrupoDebitosMit | None = None
    Cpss: GrupoDebitosMit | None = None
    RetPagamentoUnificado: GrupoDebitosMit | None = None

    def grupos(self) -> dict[str, GrupoDebitosMit]:
        return {
            nome: grupo
            for nome in GRUPOS_DE_DEBITO_MIT
            if (grupo := getattr(self, nome)) is not None
        }


class DebitoSuspensoMit(_Oficial):
    IdDebitoSuspenso: Annotated[int, Field(ge=1)]
    ValorSuspenso: Valor


class SuspensaoMit(_Oficial):
    TipoSuspensao: Literal[1, 2]
    MotivoSuspensao: Literal[1, 2, 4, 5, 8, 9, 10, 11, 12, 13] | None = None
    ComDeposito: bool | None = None
    NumeroProcesso: Annotated[str, StringConstraints(pattern=r"^([0-9]{17}|[0-9]{20})$")]
    ProcessoTerceiro: bool | None = None
    DataDecisao: Data8 | None = None
    VaraJudiciaria: Annotated[int, Field(ge=1, le=9999)] | None = None
    CodigoMunicipioSj: Annotated[str, StringConstraints(pattern=r"^[0-9]{7}$")] | None = None
    ListaDebitosSuspensos: Annotated[list[DebitoSuspensoMit], Field(min_length=1)]

    @model_validator(mode="after")
    def _judicial(self) -> Self:
        if self.TipoSuspensao == 2:
            faltam = [
                campo
                for campo in (
                    "MotivoSuspensao",
                    "ProcessoTerceiro",
                    "DataDecisao",
                    "VaraJudiciaria",
                    "CodigoMunicipioSj",
                )
                if getattr(self, campo) is None
            ]
            if self.MotivoSuspensao != 2 and self.ComDeposito is None:
                faltam.append("ComDeposito")
            if faltam:
                raise ValueError(f"suspensão judicial exige {', '.join(faltam)}")
        return self


def _exige_regime_pis_cofins(qualificacao: int, tributacao: int | None) -> bool:
    return (
        qualificacao == 9
        or (qualificacao == 1 and tributacao in (1, 2, 5, 6))
        or (qualificacao in (4, 8, 10) and tributacao not in (3, 4, 5, 7))
        or (qualificacao == 12 and tributacao != 7)
    )


class EncerrarApuracaoMit(_Escrita):
    """`ENCAPURACAO314`: encerra a apuração do período (com efeito fiscal: vira declaração na DCTFWeb).

    O envio à DCTFWeb é posterior (assíncrono): o aceite é a mensagem `MSG_0024` e o acompanhamento, o
    `SITUACAOENC315` com o `protocoloEncerramento`. Apuração em edição do mesmo período é sobrescrita (aviso da
    página). Regras de obrigatoriedade da tabela conferidas antes de gastar: movimento e `TransmissaoImediata`,
    qualificação x grupo de débito, `RegimePisCofins`, sequência de `IdEvento` e `IdDebito`, débito após evento,
    município do ouro, suspensões e suas referências. **Não conferidas** (dependem da tabela de códigos de débito
    do MIT, que as páginas não trazem; a Receita valida, `MSG_0003` e `MSG_0013`): periodicidade e sufixo do código
    (`PaDebito`, `AnoPostergado`, `TrimPostergado`, `AnoDebito`), `CnpjEstabelecimento`, `CnpjIncorporacao`,
    `CnpjScp`, `BalancoLucroReal`, a data do evento contra o fim do mês e `MSG_0030`.
    """

    SERVICO = catalogo.ENCERRAR_APURACAO_MIT
    GRUPO = ("ENCAPURACAO314",)
    servico: Literal["ENCAPURACAO314"]
    PeriodoApuracao: PeriodoApuracaoMit
    ListaEventosEspeciais: (
        Annotated[list[EventoEspecialMit], Field(min_length=1, max_length=5)] | None
    ) = None
    DadosIniciais: DadosIniciaisMit
    Debitos: DebitosMit | None = None
    ListaSuspensoes: Annotated[list[SuspensaoMit], Field(min_length=1)] | None = None
    TransmissaoImediata: bool | None = None

    @model_validator(mode="after")
    def _regras_da_apuracao(self) -> Self:
        iniciais = self.DadosIniciais
        if iniciais.SemMovimento:
            if self.Debitos is not None or self.ListaSuspensoes is not None:
                raise ValueError(
                    "apuração sem movimento não admite Debitos nem ListaSuspensoes (MSG_0004)"
                )
            if self.TransmissaoImediata is None:
                raise ValueError("TransmissaoImediata é obrigatório na apuração sem movimento")
        else:
            self._com_movimento(iniciais)
        self._conferir_eventos()
        ids = self._conferir_debitos(iniciais)
        self._conferir_suspensoes(ids)
        return self

    def _com_movimento(self, iniciais: DadosIniciaisMit) -> None:
        if self.TransmissaoImediata is not None:
            raise ValueError("TransmissaoImediata só vale para apuração sem movimento (MSG_0020)")
        if self.Debitos is None or not self.Debitos.grupos():
            raise ValueError("apuração com movimento exige ao menos um débito (MSG_0005)")
        if iniciais.VariacoesMonetarias is None:
            raise ValueError("VariacoesMonetarias é obrigatório na apuração com movimento")
        if iniciais.QualificacaoPj != 11 and iniciais.TributacaoLucro is None:
            raise ValueError("TributacaoLucro é obrigatório quando QualificacaoPj não é 11")
        if iniciais.RegimePisCofins is None and _exige_regime_pis_cofins(
            iniciais.QualificacaoPj, iniciais.TributacaoLucro
        ):
            raise ValueError(
                "RegimePisCofins é obrigatório para esta QualificacaoPj e TributacaoLucro"
            )

    def _eventos(self) -> list[EventoEspecialMit]:
        return self.ListaEventosEspeciais or []

    def _conferir_eventos(self) -> None:
        eventos = self._eventos()
        if [e.IdEvento for e in eventos] != list(range(1, len(eventos) + 1)):
            raise ValueError("IdEvento deve ser uma sequência numérica começando em 1 (MSG_0009)")
        dias = [e.DiaEvento for e in eventos]
        if dias != sorted(set(dias)):
            raise ValueError("eventos em ordem cronológica e sem repetir o dia")

    def _conferir_debitos(self, iniciais: DadosIniciaisMit) -> list[int]:
        if self.Debitos is None:
            return []
        ids: list[int] = []
        for nome, grupo in self.Debitos.grupos().items():
            permitido = _GRUPO_PERMITIDO.get(nome)
            if permitido is not None and not permitido(
                iniciais.QualificacaoPj, iniciais.TributacaoLucro
            ):
                raise ValueError(
                    f"{nome} é incompatível com QualificacaoPj e TributacaoLucro (MSG_0035)"
                )
            if grupo.ListaDebitosAposEvento is not None:
                self._conferir_apos_evento(nome, grupo.ListaDebitosAposEvento)
            ids.extend(d.IdDebito for d in grupo.debitos())
        if sorted(ids) != list(range(1, len(ids) + 1)):
            raise ValueError("IdDebito deve ser uma sequência única começando em 1 (MSG_0009)")
        return ids

    def _conferir_apos_evento(self, grupo: str, debitos: list[DebitoMit]) -> None:
        if not any(e.TipoEvento in (4, 6) for e in self._eventos()):
            raise ValueError(f"{grupo}.ListaDebitosAposEvento exige evento especial do tipo 4 ou 6")
        existentes = {e.IdEvento for e in self._eventos()}
        for debito in debitos:
            if debito.IdEventoDebito not in existentes:
                raise ValueError("IdEventoDebito precisa de um IdEvento correspondente (MSG_0011)")

    def _conferir_suspensoes(self, ids: list[int]) -> None:
        if self.ListaSuspensoes is None:
            return
        if self.ListaEventosEspeciais is not None:
            raise ValueError(
                "ListaSuspensoes não existe junto com ListaEventosEspeciais (MSG_0016)"
            )
        for suspensao in self.ListaSuspensoes:
            for suspenso in suspensao.ListaDebitosSuspensos:
                if suspenso.IdDebitoSuspenso not in ids:
                    raise ValueError(
                        "IdDebitoSuspenso precisa de um IdDebito correspondente (MSG_0011)"
                    )

    def periodo(self) -> str:
        return f"{self.PeriodoApuracao.AnoApuracao}{self.PeriodoApuracao.MesApuracao:02d}"


class ConsultarSituacaoEncerramentoMit(_Pedido):
    """`SITUACAOENC315` (`/Apoiar`, gratuito): o encerramento é assíncrono; o protocolo vem do `ENCAPURACAO314`."""

    SERVICO = catalogo.SITUACAO_ENCERRAMENTO_MIT
    servico: Literal["SITUACAOENC315"]
    protocoloEncerramento: Annotated[str, StringConstraints(min_length=1)]


class ConsultarApuracaoMit(_Pedido):
    SERVICO = catalogo.CONSULTAR_APURACAO_MIT
    servico: Literal["CONSAPURACAO316"]
    idApuracao: Annotated[int, Field(ge=0)]


class ListarApuracoesMit(_Pedido):
    SERVICO = catalogo.LISTAR_APURACOES_MIT
    servico: Literal["LISTAAPURACOES317"]
    anoApuracao: Ano
    mesApuracao: Mes | None = None
    situacaoApuracao: Literal[1, 2, 3, 4] | None = Field(
        default=None,
        description="1 e 2 em edição, 3 encerrada, 4 encerramento em curso (dados_de_dominio)",
    )


def _apuracoes_do_mit(dados: Any) -> list[dict[str, Any]]:
    lista = dados.get("Apuracoes") if isinstance(dados, dict) else None
    return [a for a in lista or [] if isinstance(a, dict) and a.get("idApuracao") is not None]


async def _indice_mit(chamada: integra.Chamada, periodo: str) -> integra.Indice:
    """Os `idApuracao` do período; `MSG_0025` (não existem apurações) é índice vazio, em 200 ou recusa."""
    try:
        resposta = await chamada(
            catalogo.LISTAR_APURACOES_MIT,
            {"anoApuracao": int(periodo[:4]), "mesApuracao": int(periodo[4:])},
        )
    except RecusaDefinitiva as erro:
        if _sem_registro(erro, "MSG_0025"):
            return {"apuracoes": []}
        raise
    return {"apuracoes": sorted(str(a["idApuracao"]) for a in _apuracoes_do_mit(resposta.dados))}


async def _prova_mit(chamada: integra.Chamada, numero: str) -> Resposta:
    return await chamada(catalogo.CONSULTAR_APURACAO_MIT, {"idApuracao": int(numero)})


def _id_apuracao(dados: Any) -> str | None:
    identificador = dados.get("idApuracao") if isinstance(dados, dict) else None
    return None if identificador is None else str(identificador)


MIT: Final = integra.Reconciliacao.de_periodo(
    "apuracoes", "numero_declaracao", _indice_mit, _prova_mit, _id_apuracao
)


# -- Parcelamentos do Simples Nacional e do MEI --------------------------------------------------------------------

#: `AAAAMM` como número (as páginas mandam `Número (AAAAMM)`), com mês de 01 a 12.


def _mes_do_ano_mes(valor: int) -> int:
    if not 1 <= valor % 100 <= 12:
        raise ValueError("AAAAMM com mês de 01 a 12")
    return valor


AnoMes = Annotated[int, Field(ge=200001, le=209912), AfterValidator(_mes_do_ano_mes)]


class _SemEntradaParcelamento(_Pedido):
    """`PEDIDOSPARC` e `PARCELASPARAGERAR`: "não há necessidade de parâmetro de entrada" (`dados` vazio; com valor a
    Receita recusa, `ER_N007`)."""


class _NumeroDoParcelamento(_Pedido):
    numeroParcelamento: Annotated[int, Field(ge=0)]


class _DetalheDePagamento(_NumeroDoParcelamento):
    anoMesParcela: AnoMes = Field(description="mês da parcela paga (AAAAMM)")


class _EmitirDasParcelamento(_Escrita):
    """`GERARDAS`: o DAS de uma parcela do parcelamento (PDF em base64). Trava por parcela: a parcela é o período."""

    parcelaParaEmitir: AnoMes = Field(description="ano e mês da parcela (AAAAMM)")

    def periodo(self) -> str:
        return str(self.parcelaParaEmitir)


class PedidosParcsn(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCSN"].pedidos
    servico: Literal["PEDIDOSPARC163"]


class ObterParcsn(_NumeroDoParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCSN"].obter
    servico: Literal["OBTERPARC164"]


class ParcelasParcsn(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCSN"].parcelas
    servico: Literal["PARCELASPARAGERAR162"]


class DetalheParcsn(_DetalheDePagamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCSN"].detalhe
    servico: Literal["DETPAGTOPARC165"]


class DasParcelamentoParcsn(_EmitirDasParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCSN"].gerar_das
    GRUPO = ("GERARDAS161",)
    servico: Literal["GERARDAS161"]


class PedidosParcsnEsp(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCSN-ESP"].pedidos
    servico: Literal["PEDIDOSPARC173"]


class ObterParcsnEsp(_NumeroDoParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCSN-ESP"].obter
    servico: Literal["OBTERPARC174"]


class ParcelasParcsnEsp(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCSN-ESP"].parcelas
    servico: Literal["PARCELASPARAGERAR172"]


class DetalheParcsnEsp(_DetalheDePagamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCSN-ESP"].detalhe
    servico: Literal["DETPAGTOPARC175"]


class DasParcelamentoParcsnEsp(_EmitirDasParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCSN-ESP"].gerar_das
    GRUPO = ("GERARDAS171",)
    servico: Literal["GERARDAS171"]


class PedidosPertsn(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PERTSN"].pedidos
    servico: Literal["PEDIDOSPARC183"]


class ObterPertsn(_NumeroDoParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PERTSN"].obter
    servico: Literal["OBTERPARC184"]


class ParcelasPertsn(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PERTSN"].parcelas
    servico: Literal["PARCELASPARAGERAR182"]


class DetalhePertsn(_DetalheDePagamento):
    SERVICO = catalogo.PARCELAMENTOS["PERTSN"].detalhe
    servico: Literal["DETPAGTOPARC185"]


class DasParcelamentoPertsn(_EmitirDasParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PERTSN"].gerar_das
    GRUPO = ("GERARDAS181",)
    servico: Literal["GERARDAS181"]


class PedidosRelpsn(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["RELPSN"].pedidos
    servico: Literal["PEDIDOSPARC193"]


class ObterRelpsn(_NumeroDoParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["RELPSN"].obter
    servico: Literal["OBTERPARC194"]


class ParcelasRelpsn(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["RELPSN"].parcelas
    servico: Literal["PARCELASPARAGERAR192"]


class DetalheRelpsn(_DetalheDePagamento):
    SERVICO = catalogo.PARCELAMENTOS["RELPSN"].detalhe
    servico: Literal["DETPAGTOPARC195"]


class DasParcelamentoRelpsn(_EmitirDasParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["RELPSN"].gerar_das
    GRUPO = ("GERARDAS191",)
    servico: Literal["GERARDAS191"]


class PedidosParcmei(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCMEI"].pedidos
    servico: Literal["PEDIDOSPARC203"]


class ObterParcmei(_NumeroDoParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCMEI"].obter
    servico: Literal["OBTERPARC204"]


class ParcelasParcmei(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCMEI"].parcelas
    servico: Literal["PARCELASPARAGERAR202"]


class DetalheParcmei(_DetalheDePagamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCMEI"].detalhe
    servico: Literal["DETPAGTOPARC205"]


class DasParcelamentoParcmei(_EmitirDasParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCMEI"].gerar_das
    GRUPO = ("GERARDAS201",)
    servico: Literal["GERARDAS201"]


class PedidosParcmeiEsp(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCMEI-ESP"].pedidos
    servico: Literal["PEDIDOSPARC213"]


class ObterParcmeiEsp(_NumeroDoParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCMEI-ESP"].obter
    servico: Literal["OBTERPARC214"]


class ParcelasParcmeiEsp(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCMEI-ESP"].parcelas
    servico: Literal["PARCELASPARAGERAR212"]


class DetalheParcmeiEsp(_DetalheDePagamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCMEI-ESP"].detalhe
    servico: Literal["DETPAGTOPARC215"]


class DasParcelamentoParcmeiEsp(_EmitirDasParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PARCMEI-ESP"].gerar_das
    GRUPO = ("GERARDAS211",)
    servico: Literal["GERARDAS211"]


class PedidosPertmei(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PERTMEI"].pedidos
    servico: Literal["PEDIDOSPARC223"]


class ObterPertmei(_NumeroDoParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PERTMEI"].obter
    servico: Literal["OBTERPARC224"]


class ParcelasPertmei(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PERTMEI"].parcelas
    servico: Literal["PARCELASPARAGERAR222"]


class DetalhePertmei(_DetalheDePagamento):
    SERVICO = catalogo.PARCELAMENTOS["PERTMEI"].detalhe
    servico: Literal["DETPAGTOPARC225"]


class DasParcelamentoPertmei(_EmitirDasParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["PERTMEI"].gerar_das
    GRUPO = ("GERARDAS221",)
    servico: Literal["GERARDAS221"]


class PedidosRelpmei(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["RELPMEI"].pedidos
    servico: Literal["PEDIDOSPARC233"]


class ObterRelpmei(_NumeroDoParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["RELPMEI"].obter
    servico: Literal["OBTERPARC234"]


class ParcelasRelpmei(_SemEntradaParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["RELPMEI"].parcelas
    servico: Literal["PARCELASPARAGERAR232"]


class DetalheRelpmei(_DetalheDePagamento):
    SERVICO = catalogo.PARCELAMENTOS["RELPMEI"].detalhe
    servico: Literal["DETPAGTOPARC235"]


class DasParcelamentoRelpmei(_EmitirDasParcelamento):
    SERVICO = catalogo.PARCELAMENTOS["RELPMEI"].gerar_das
    GRUPO = ("GERARDAS231",)
    servico: Literal["GERARDAS231"]


# -- registro ------------------------------------------------------------------------------------------------------

Consulta = Annotated[
    ObterProcuracao
    | ConsultarAnosRegime
    | ConsultarOpcaoRegime
    | ConsultarResolucaoRegime
    | ConsultarDeclaracoesDefis
    | ConsultarUltimaDefis
    | ConsultarDefis
    | ConsultarDividaAtivaMei
    | ConsultarDadosCcmei
    | ConsultarSituacaoCcmei
    | ConsultarDasnSimei
    | ConsultarPagamentos
    | ContarPagamentos
    | ConsultarReceitaSicalc
    | SolicitarProtocoloSitfis
    | EmitirRelatorioSitfis
    | ListarMensagens
    | DetalharMensagem
    | IndicadorNovasMensagens
    | QuantidadeMensagens
    | AnexosMensagem
    | UrlAnexo
    | ConsultarDte
    | ConsultarReciboDctfweb
    | ConsultarDeclaracaoCompletaDctfweb
    | ConsultarXmlDctfweb
    | ConsultarSituacaoEncerramentoMit
    | ConsultarApuracaoMit
    | ListarApuracoesMit
    | PedidosParcsn
    | ObterParcsn
    | ParcelasParcsn
    | DetalheParcsn
    | PedidosParcsnEsp
    | ObterParcsnEsp
    | ParcelasParcsnEsp
    | DetalheParcsnEsp
    | PedidosPertsn
    | ObterPertsn
    | ParcelasPertsn
    | DetalhePertsn
    | PedidosRelpsn
    | ObterRelpsn
    | ParcelasRelpsn
    | DetalheRelpsn
    | PedidosParcmei
    | ObterParcmei
    | ParcelasParcmei
    | DetalheParcmei
    | PedidosParcmeiEsp
    | ObterParcmeiEsp
    | ParcelasParcmeiEsp
    | DetalheParcmeiEsp
    | PedidosPertmei
    | ObterPertmei
    | ParcelasPertmei
    | DetalhePertmei
    | PedidosRelpmei
    | ObterRelpmei
    | ParcelasRelpmei
    | DetalheRelpmei,
    Field(discriminator="servico"),
]
Transmissao = Annotated[
    EfetuarOpcaoRegime
    | TransmitirDefis
    | AtualizarBeneficioMei
    | TransmitirDasnSimei
    | TransmitirDctfweb
    | EncerrarApuracaoMit,
    Field(discriminator="servico"),
]
#: Geração de guia ou documento (`/Emitir`) sem efeito na apuração: repetição segura pela idempotência.
Emissao = Annotated[
    GerarDasMei
    | GerarDasMeiCodigoBarras
    | EmitirCcmei
    | GerarDasExcesso
    | EmitirComprovante
    | GerarDarf
    | GerarDarfCodigoBarras
    | GerarGuiaDctfweb
    | GerarGuiaAndamentoDctfweb
    | DasParcelamentoParcsn
    | DasParcelamentoParcsnEsp
    | DasParcelamentoPertsn
    | DasParcelamentoRelpsn
    | DasParcelamentoParcmei
    | DasParcelamentoParcmeiEsp
    | DasParcelamentoPertmei
    | DasParcelamentoRelpmei,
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
    "TRANSDECLARACAO151": DASNSIMEI,
    "TRANSDECLARACAO310": DCTFWEB,
    "ENCAPURACAO314": MIT,
}
#: Por que a operação não tem consulta que prove (o que a resposta da reconciliação explica a quem opera).
SEM_CONSULTA: Final[dict[str, str]] = {
    "GERARDASPROCESSO18": (
        "DAS de processo não tem consulta por período no Integra Contador: confira no Portal do Simples "
        "Nacional antes de pedir outro"
    ),
    **dict.fromkeys(
        GRUPO_DAS_MEI,
        "o PGMEI não tem consulta do DAS emitido no Integra Contador: confira no PGMEI (pagamento ou DAS "
        "do período) antes de pedir outro",
    ),
    "ATUBENEFICIO23": (
        "o PGMEI não tem consulta do benefício registrado no Integra Contador: confira a apuração no PGMEI "
        "antes de repetir"
    ),
    "EMITIRCCMEI121": (
        "o CCMEI emitido não fica registrado em consulta: emitir de novo só gera outro PDF do mesmo certificado"
    ),
    "COMPARRECADACAO72": (
        "o comprovante de arrecadação não fica registrado em consulta: emitir de novo só gera outro PDF do "
        "mesmo pagamento"
    ),
    **dict.fromkeys(
        ("CONSOLIDARGERARDARF51", "GERARDARFCODBARRA53"),
        "o Sicalc não tem consulta do DARF emitido (os pagamentos só listam o que foi pago): confira antes de "
        "pedir outro",
    ),
    **dict.fromkeys(
        ("GERARGUIA31", "GERARGUIAANDAMENTO313"),
        "nenhum serviço publicado do Integra-DCTFWeb lista as guias emitidas: confira no e-CAC (DCTFWeb) antes de "
        "pedir outra",
    ),
    **dict.fromkeys(
        (
            "GERARDAS161",
            "GERARDAS171",
            "GERARDAS181",
            "GERARDAS191",
            "GERARDAS201",
            "GERARDAS211",
            "GERARDAS221",
            "GERARDAS231",
        ),
        "o Integra-Parcelamento não lista os DAS emitidos (o detalhe de pagamento só traz parcela paga): "
        "confira no Portal do Simples Nacional ou no e-CAC o parcelamento antes de pedir outro",
    ),
    "GERARDASEXCESSO153": (
        "a consulta da DASN-SIMEI não lista o DAS de excesso emitido depois da entrega: confira no PGMEI antes "
        "de pedir outro"
    ),
}

__all__ = [
    "RECONCILIACOES",
    "SEM_CONSULTA",
    "Consulta",
    "Emissao",
    "Transmissao",
    "tipo_ni",
]
