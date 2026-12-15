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
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.core.xml_seguro import ler_xml_externo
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
    assert (
        recibo is not None
    )  # a prova só é pedida depois de o índice ter achado a declaração ativa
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
    | ConsultarXmlDctfweb,
    Field(discriminator="servico"),
]
Transmissao = Annotated[
    EfetuarOpcaoRegime
    | TransmitirDefis
    | AtualizarBeneficioMei
    | TransmitirDasnSimei
    | TransmitirDctfweb,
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
    | GerarGuiaAndamentoDctfweb,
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
