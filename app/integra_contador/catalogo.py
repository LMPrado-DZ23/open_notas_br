"""Endereços, tipos de caminho e serviços do Integra Contador usados pelo motor.

Cada serviço declara `idSistema`, `idServico`, `versaoSistema` e o tipo (caminho) como estão no Catálogo de
Serviços oficial (`F-IC-CATALOGO`, `doc-catalogo-de-servicos.html`) e na página de especificação do serviço
(`F-IC-DOC-PAGINAS-20261213`). `tests/test_integra_contador_cliente.py` confere cada um contra o catálogo baixado:
id inventado não passa. O `sequencial` é a coluna "Sequencial" do catálogo (vai no `X-Request-Tag`) e
`procuracao` são os nomes do serviço no e-CAC da tabela Serviços x Procuração (`F-IC-SERVICOS-X-PROCURACOES`),
os mesmos que o `OBTERPROCURACAO41` devolve em `sistemas`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

#: Guia rápido (`pt/quick_start/`, no arquivo de páginas): o `POST` de autenticação com e-CNPJ em mTLS.
URL_AUTENTICACAO: Final = "https://autenticacao.sapi.serpro.gov.br/authenticate"
#: `servers` do OpenAPI oficial (`F-IC-OPENAPI-PROD`, `api-integra-contador-sp.yaml`).
URL_GATEWAY: Final = "https://gateway.apiserpro.serpro.gov.br/integra-contador/v1"
#: Política de timeout (`F-IC-TIMEOUT`): teto síncrono de 30 s no gateway.
TIMEOUT_S: Final = 30.0


class TipoCaminho(StrEnum):
    """Coluna "Tipo" do catálogo = caminho `POST /{tipo}` do OpenAPI."""

    APOIAR = "Apoiar"
    CONSULTAR = "Consultar"
    DECLARAR = "Declarar"
    EMITIR = "Emitir"
    MONITORAR = "Monitorar"

    @property
    def muda_estado(self) -> bool:
        """`/Declarar` e `/Emitir` mudam estado na Receita: falha depois do envio é resultado indeterminado."""
        return self in (TipoCaminho.DECLARAR, TipoCaminho.EMITIR)


@dataclass(frozen=True, slots=True)
class Servico:
    id_sistema: str
    id_servico: str
    tipo: TipoCaminho
    #: Página de especificação (membro do arquivo `doc-integra-contador-paginas-20261213.tar.xz`).
    pagina: str
    versao: str = "1.0"
    sequencial: int = 0
    procuracao: tuple[str, ...] = ()
    #: HTTP de sucesso do serviço. Além do 200, `doc-codigos-de-retorno.html` lista o 202 e o 204 (processamento
    #: assíncrono, só onde a página do serviço os descreve) e o 304 (termo de autorização em cache). Em outro
    #: serviço, esses códigos estão fora do contrato.
    sucessos: frozenset[int] = frozenset({200})
    #: Trecho do código de mensagem que a página manda conferir antes de dar o pedido por aceito (o MIT: "Se for
    #: `MSG_0024`, a apuração foi aceita"). Vazio = o 200 basta. Sem ele, a escrita fica indeterminada.
    aceite: str = ""


_PREFIXO = "pt__solucoes__"

#: Nomes do serviço no e-CAC (tabela Serviços x Procuração).
PROCURACAO_PGDASD: Final = ("PGDAS-D - a partir de 01/2018",)
PROCURACAO_REGIME: Final = ("Simples Nacional - Opção pelo Regime de Apuração de Receitas",)


def _servico(
    sistema: str,
    id_servico: str,
    tipo: TipoCaminho,
    pagina: str,
    sequencial: int,
    procuracao: tuple[str, ...] = (),
    versao: str = "1.0",
    sucessos: frozenset[int] = frozenset({200}),
    aceite: str = "",
) -> Servico:
    return Servico(
        sistema,
        id_servico,
        tipo,
        f"{_PREFIXO}{pagina}.html",
        versao=versao,
        sequencial=sequencial,
        procuracao=procuracao,
        sucessos=sucessos,
        aceite=aceite,
    )


def _pgdasd(id_servico: str, tipo: TipoCaminho, pagina: str, sequencial: int) -> Servico:
    return _servico(
        "PGDASD",
        id_servico,
        tipo,
        f"integra-sn__pgdasd__servicos__{pagina}",
        sequencial,
        PROCURACAO_PGDASD,
    )


TRANSMITIR_DECLARACAO = _pgdasd(
    "TRANSDECLARACAO11", TipoCaminho.DECLARAR, "entregar_declaracao_mensal_entrada", 1
)
GERAR_DAS = _pgdasd("GERARDAS12", TipoCaminho.EMITIR, "gerar_das", 2)
CONSULTAR_DECLARACOES = _pgdasd(
    "CONSDECLARACAO13", TipoCaminho.CONSULTAR, "consultar_declaracao_por_ano_pa", 3
)
CONSULTAR_ULTIMA_DECLARACAO = _pgdasd(
    "CONSULTIMADECREC14", TipoCaminho.CONSULTAR, "consultar_ultima_declaracao_recibo", 4
)
CONSULTAR_DECLARACAO = _pgdasd(
    "CONSDECREC15", TipoCaminho.CONSULTAR, "consultar_declaracao_recibo", 5
)
CONSULTAR_EXTRATO_DAS = _pgdasd(
    "CONSEXTRATO16", TipoCaminho.CONSULTAR, "consultar_extrato_do_das", 6
)
GERAR_DAS_COBRANCA = _pgdasd("GERARDASCOBRANCA17", TipoCaminho.EMITIR, "gerar_dascobranca", 7)
GERAR_DAS_PROCESSO = _pgdasd("GERARDASPROCESSO18", TipoCaminho.EMITIR, "gerar_dasprocesso", 8)
GERAR_DAS_AVULSO = _pgdasd("GERARDASAVULSO19", TipoCaminho.EMITIR, "gerar_dasavulso", 9)

# -- Regime de apuração (Integra-SN, REGIMEAPURACAO) ---------------------------------------------------------


def _regime(id_servico: str, tipo: TipoCaminho, pagina: str, sequencial: int) -> Servico:
    return _servico(
        "REGIMEAPURACAO",
        id_servico,
        tipo,
        f"integra-sn__regime__servicos__{pagina}",
        sequencial,
        PROCURACAO_REGIME,
    )


EFETUAR_OPCAO_REGIME = _regime("EFETUAROPCAOREGIME101", TipoCaminho.DECLARAR, "efetuar_opcao", 10)
CONSULTAR_ANOS_REGIME = _regime(
    "CONSULTARANOSCALENDARIOS102", TipoCaminho.CONSULTAR, "consultar_anos_calendarios", 11
)
CONSULTAR_OPCAO_REGIME = _regime(
    "CONSULTAROPCAOREGIME103", TipoCaminho.CONSULTAR, "consultar_opcao", 12
)
CONSULTAR_RESOLUCAO_REGIME = _regime(
    "CONSULTARRESOLUCAO104", TipoCaminho.CONSULTAR, "consultar_resolucao", 13
)

# -- DEFIS (Integra-SN) ----------------------------------------------------------------------------------------


def _defis(id_servico: str, tipo: TipoCaminho, pagina: str, sequencial: int) -> Servico:
    return _servico(
        "DEFIS",
        id_servico,
        tipo,
        f"integra-sn__defis__servicos__{pagina}",
        sequencial,
        PROCURACAO_PGDASD,
    )


TRANSMITIR_DEFIS = _defis("TRANSDECLARACAO141", TipoCaminho.DECLARAR, "entregar_entrada", 14)
CONSULTAR_DECLARACOES_DEFIS = _defis(
    "CONSDECLARACAO142", TipoCaminho.CONSULTAR, "consultar_declaracoes", 15
)
CONSULTAR_ULTIMA_DEFIS = _defis(
    "CONSULTIMADECREC143", TipoCaminho.CONSULTAR, "consultar_ultimadeclaracaorecibo", 16
)
CONSULTAR_DEFIS = _defis("CONSDECREC144", TipoCaminho.CONSULTAR, "consultar_declaracaorecibo", 17)

# -- Procurações e Autentica Procurador --------------------------------------------------------------------------

OBTER_PROCURACAO = _servico(
    "PROCURACOES",
    "OBTERPROCURACAO41",
    TipoCaminho.CONSULTAR,
    "integra-procuracoes__procuracoes__servicos__obter_procuracao",
    45,
    versao="1",
)
ENVIAR_TERMO_PROCURADOR = _servico(
    "AUTENTICAPROCURADOR",
    "ENVIOXMLASSINADO81",
    TipoCaminho.APOIAR,
    "integra-contador-gerenciador__autenticaprocurador__servicos__envio_de_xml_assinado",
    57,
    sucessos=frozenset({200, 304}),
)

# -- MEI (Integra-MEI): PGMEI, CCMEI e DASN-SIMEI ------------------------------------------------------------------

#: As páginas de GERARDASPDF21, GERARDASCODBARRA22 e EMITIRCCMEI121 não mostram `versaoSistema` (nem no exemplo):
#: vale o "1.0" que os outros serviços do mesmo sistema mostram no exemplo de entrada.
PROCURACAO_DASNSIMEI: Final = ("Consulta Declaração do Microempreendedor Individual",)


def _mei(
    sistema: str,
    id_servico: str,
    tipo: TipoCaminho,
    pagina: str,
    sequencial: int,
    procuracao: tuple[str, ...] = (),
) -> Servico:
    return _servico(
        sistema,
        id_servico,
        tipo,
        f"integra-mei__{sistema.lower()}__servicos__{pagina}",
        sequencial,
        procuracao,
    )


GERAR_DAS_MEI = _mei("PGMEI", "GERARDASPDF21", TipoCaminho.EMITIR, "gerar_das", 18)
GERAR_DAS_MEI_CODIGO_BARRAS = _mei(
    "PGMEI", "GERARDASCODBARRA22", TipoCaminho.EMITIR, "gerar_das_cod_barras", 19
)
ATUALIZAR_BENEFICIO_MEI = _mei(
    "PGMEI", "ATUBENEFICIO23", TipoCaminho.EMITIR, "atualizar_beneficio", 20
)
CONSULTAR_DIVIDA_ATIVA_MEI = _mei(
    "PGMEI", "DIVIDAATIVA24", TipoCaminho.CONSULTAR, "consultar_divida_ativa", 21
)
EMITIR_CCMEI = _mei("CCMEI", "EMITIRCCMEI121", TipoCaminho.EMITIR, "emitir_ccmei", 22)
CONSULTAR_DADOS_CCMEI = _mei(
    "CCMEI", "DADOSCCMEI122", TipoCaminho.CONSULTAR, "consultar_dados_ccmei", 23
)
CONSULTAR_SITUACAO_CCMEI = _mei(
    "CCMEI",
    "CCMEISITCADASTRAL123",
    TipoCaminho.CONSULTAR,
    "consultar_situacao_cadastral_ccmei",
    24,
)
TRANSMITIR_DASNSIMEI = _mei(
    "DASNSIMEI", "TRANSDECLARACAO151", TipoCaminho.DECLARAR, "entregar_declaracao", 25
)
CONSULTAR_DASNSIMEI = _mei(
    "DASNSIMEI",
    "CONSULTIMADECREC152",
    TipoCaminho.CONSULTAR,
    "consultar_declaracao",
    26,
    PROCURACAO_DASNSIMEI,
)
GERAR_DAS_EXCESSO = _mei(
    "DASNSIMEI",
    "GERARDASEXCESSO153",
    TipoCaminho.EMITIR,
    "emitir_das_excesso",
    27,
    PROCURACAO_DASNSIMEI,
)
# -- Pagamentos, Sicalc e situação fiscal -----------------------------------------------------------------------------

PROCURACAO_PAGAMENTOS: Final = ("Pagamentos - Comprovante de Arrecadação",)
PROCURACAO_SITFIS: Final = ("Situação Fiscal do Contribuinte",)


def _pagtoweb(id_servico: str, tipo: TipoCaminho, pagina: str, sequencial: int) -> Servico:
    return _servico(
        "PAGTOWEB",
        id_servico,
        tipo,
        f"integra-pagamento__pagtoweb__servicos__{pagina}",
        sequencial,
        PROCURACAO_PAGAMENTOS,
    )


CONSULTAR_PAGAMENTOS = _pagtoweb("PAGAMENTOS71", TipoCaminho.CONSULTAR, "consulta_pagamento", 54)
EMITIR_COMPROVANTE = _pagtoweb(
    "COMPARRECADACAO72", TipoCaminho.EMITIR, "emite_comprovante_pagamento", 55
)
CONTAR_PAGAMENTOS = _pagtoweb(
    "CONTACONSDOCARRPG73", TipoCaminho.CONSULTAR, "conta_consulta_pagamento", 56
)


def _sicalc(id_servico: str, tipo: TipoCaminho, pagina: str, sequencial: int) -> Servico:
    return _servico(
        "SICALC",
        id_servico,
        tipo,
        f"integra-sicalc__sicalc__servicos__{pagina}",
        sequencial,
        versao="2.9",
    )


GERAR_DARF = _sicalc("CONSOLIDARGERARDARF51", TipoCaminho.EMITIR, "consolidar_emitir_um_darf", 46)
CONSULTAR_RECEITA_SICALC = _sicalc(
    "CONSULTAAPOIORECEITAS52", TipoCaminho.APOIAR, "apoio_consulta_receitas_do_sicalc", 47
)
GERAR_DARF_CODIGO_BARRAS = _sicalc(
    "GERARDARFCODBARRA53", TipoCaminho.EMITIR, "consolidar_emitir_codbarras", 48
)
#: SITFIS (`pt/solucoes/integra-sitfis/`): o protocolo vem pelo `/Apoiar` (304 com o protocolo em cache no `etag`);
#: o relatório pelo `/Emitir`, com 202 (em processamento, `tempoEspera`) e 204 (nova espera no `etag`).
SOLICITAR_PROTOCOLO_SITFIS = _servico(
    "SITFIS",
    "SOLICITARPROTOCOLO91",
    TipoCaminho.APOIAR,
    "integra-sitfis__sitfis__servicos__apoiar_relatorio",
    63,
    PROCURACAO_SITFIS,
    versao="2.0",
    sucessos=frozenset({200, 304}),
)
EMITIR_RELATORIO_SITFIS = _servico(
    "SITFIS",
    "RELATORIOSITFIS92",
    TipoCaminho.EMITIR,
    "integra-sitfis__sitfis__servicos__emitir_relatorio",
    64,
    PROCURACAO_SITFIS,
    versao="2.0",
    sucessos=frozenset({200, 202, 204}),
)

# -- Caixa Postal e DTE (Integra-CaixaPostal) ----------------------------------------------------------------------

#: Tabela Serviços x Procuração: 00006 (MSGCONTRIBUINTE61 a INNOVAMSG63) e 00050 (CONSULTASITUACAODTE111).
PROCURACAO_CAIXA_POSTAL: Final = ("Caixa Postal - Mensagens",)
PROCURACAO_DTE: Final = ("Caixa Postal - Termo de Opção pelo Domicílio Tributário Eletrônico",)


def _caixa_postal(id_servico: str, tipo: TipoCaminho, pagina: str, sequencial: int = 0) -> Servico:
    return _servico(
        "CAIXAPOSTAL",
        id_servico,
        tipo,
        f"integra-caixapostal__caixapostal__servicos__{pagina}",
        sequencial,
        PROCURACAO_CAIXA_POSTAL,
    )


LISTAR_MENSAGENS = _caixa_postal(
    "MSGCONTRIBUINTE61", TipoCaminho.CONSULTAR, "obter_lista_de_mensagens_por_contribuintes", 50
)
#: A execução registra a ciência da intimação (art. 23, § 2º, III, do Decreto 70.235/1972, aviso da página).
DETALHAR_MENSAGEM = _caixa_postal(
    "MSGDETALHAMENTO62", TipoCaminho.CONSULTAR, "obter_detalhes_de_uma_mensagem_especifica", 51
)
#: Monitorar desde a versão 1.0.1 (changelog): não bilhetado, é o gatilho de aviso de mensagem nova.
INDICADOR_NOVAS_MENSAGENS = _caixa_postal(
    "INNOVAMSG63", TipoCaminho.MONITORAR, "obter_indicador_de_novas_mensagens", 52
)
#: QTQMSG64, ANEXOSMSG65 e URLANEXOMSG66 têm página de especificação (liberação em 31/10/2026), mas não constam do
#: Catálogo de Serviços baixado nem da tabela Serviços x Procuração: sem `sequencial` (não vai no `X-Request-Tag`),
#: o caminho `/Consultar` é o dos serviços irmãos e a procuração é a do sistema (inferidas, ver `FORA_DO_CATALOGO`).
QUANTIDADE_MENSAGENS = _caixa_postal(
    "QTQMSG64", TipoCaminho.CONSULTAR, "obter_quantidade_de_mensagens"
)
ANEXOS_MENSAGEM = _caixa_postal(
    "ANEXOSMSG65", TipoCaminho.CONSULTAR, "obter_anexos_de_uma_mensagem"
)
URL_ANEXO = _caixa_postal("URLANEXOMSG66", TipoCaminho.CONSULTAR, "obter_url_pre_assinada_de_anexo")
CONSULTAR_DTE = _servico(
    "DTE",
    "CONSULTASITUACAODTE111",
    TipoCaminho.CONSULTAR,
    "integra-caixapostal__dte__servicos__obter_indicador_dte",
    53,
    PROCURACAO_DTE,
)

# -- DCTFWeb (Integra-DCTFWeb) ---------------------------------------------------------------------------------------

#: Tabela Serviços x Procuração: 00103 para todos os serviços da DCTFWeb com linha na tabela.
PROCURACAO_DCTFWEB: Final = ("Acessar o sistema DCTFWeb",)


def _dctfweb(id_servico: str, tipo: TipoCaminho, pagina: str, sequencial: int) -> Servico:
    return _servico(
        "DCTFWEB",
        id_servico,
        tipo,
        f"integra-dctfweb__dctfweb__servicos__{pagina}",
        sequencial,
        PROCURACAO_DCTFWEB,
    )


GERAR_GUIA_DCTFWEB = _dctfweb("GERARGUIA31", TipoCaminho.EMITIR, "gerar_guia", 28)
CONSULTAR_RECIBO_DCTFWEB = _dctfweb("CONSRECIBO32", TipoCaminho.CONSULTAR, "consultar_recibo", 29)
CONSULTAR_DECLARACAO_COMPLETA_DCTFWEB = _dctfweb(
    "CONSDECCOMPLETA33", TipoCaminho.CONSULTAR, "consultar_declaracao_completa", 30
)
CONSULTAR_XML_DCTFWEB = _dctfweb(
    "CONSXMLDECLARACAO38", TipoCaminho.CONSULTAR, "consultar_xml_declaracao", 35
)
TRANSMITIR_DCTFWEB = _dctfweb("TRANSDECLARACAO310", TipoCaminho.DECLARAR, "entregar_declaracao", 37)
GERAR_GUIA_ANDAMENTO_DCTFWEB = _dctfweb(
    "GERARGUIAANDAMENTO313", TipoCaminho.EMITIR, "gerar_guia_andamento", 40
)

# -- MIT (Integra-DCTFWeb) -------------------------------------------------------------------------------------------

#: O MIT não consta da tabela Serviços x Procuração: sem preflight de procuração (o 403 é cobrado).


def _mit(
    id_servico: str, tipo: TipoCaminho, pagina: str, sequencial: int, aceite: str = ""
) -> Servico:
    return _servico(
        "MIT",
        id_servico,
        tipo,
        f"integra-dctfweb__mit__servicos__{pagina}",
        sequencial,
        aceite=aceite,
    )


#: `MSG_0024` é o aceite que a página manda conferir: 200 sem ele não prova que a apuração foi enviada.
ENCERRAR_APURACAO_MIT = _mit(
    "ENCAPURACAO314", TipoCaminho.DECLARAR, "encerrar_apuracao", 41, aceite="MSG_0024"
)
#: Apoiar: gratuito, a consulta do protocolo devolvido pelo encerramento.
SITUACAO_ENCERRAMENTO_MIT = _mit(
    "SITUACAOENC315", TipoCaminho.APOIAR, "consultar_situacao_encerramento", 42
)
CONSULTAR_APURACAO_MIT = _mit("CONSAPURACAO316", TipoCaminho.CONSULTAR, "consultar_apuracao", 43)
LISTAR_APURACOES_MIT = _mit(
    "LISTAAPURACOES317", TipoCaminho.CONSULTAR, "consultar_apuracao_ano_mes", 44
)

# -- Parcelamentos do Simples Nacional e do MEI (Integra-Parcelamento) ----------------------------------------------


@dataclass(frozen=True, slots=True)
class ServicosDeParcelamento:
    """Os cinco serviços de um sistema de parcelamento (a mesma entrada em todos os sistemas)."""

    sistema: str
    gerar_das: Servico
    parcelas: Servico
    pedidos: Servico
    obter: Servico
    detalhe: Servico

    def todos(self) -> tuple[Servico, ...]:
        return (self.gerar_das, self.parcelas, self.pedidos, self.obter, self.detalhe)


#: `(idSistema, número do grupo no catálogo, nome do sistema nas páginas, procuração do e-CAC)`. A tabela Serviços x
#: Procuração traz código e nome ("00076 - Parcelamento de Débitos do Simples Nacional; 00188 - ..."); o
#: `OBTERPROCURACAO41` devolve o nome, e qualquer um dos nomes do serviço basta.
_SISTEMAS_DE_PARCELAMENTO: Final = (
    (
        "PARCSN",
        16,
        "parcsn",
        (
            "Parcelamento de Débitos do Simples Nacional",
            "Solicitar, acompanhar e emitir DAS de parcelamento",
        ),
    ),
    ("PARCSN-ESP", 17, "parcsn_esp", ("Parcelamento Especial Simples Nacional",)),
    ("PERTSN", 18, "pertsn", ("Programa Especial Regularização Tributária - PERT-SN",)),
    ("RELPSN", 19, "relpsn", ("Parcelar dívidas do SN pela LC 193/2022 (RELP)",)),
    ("PARCMEI", 20, "parcmei", ("Parcelamento - Microempreendedor Individual",)),
    (
        "PARCMEI-ESP",
        21,
        "parcmei_esp",
        ("Parcelamento Especial - Microempreendedor Individual",),
    ),
    (
        "PERTMEI",
        22,
        "pertmei",
        ("Programa Especial de Regularização Tributária - PERT-MEI",),
    ),
    ("RELPMEI", 23, "relpmei", ("Parcelar dívidas do MEI pela LC 193/2022 (RELP)",)),
)


def _parcelamento(
    sistema: str, grupo: int, pagina: str, procuracao: tuple[str, ...]
) -> ServicosDeParcelamento:
    """Sequencial do catálogo: 65 mais 5 por sistema, na ordem GERARDAS, PARCELAS, PEDIDOS, OBTER e DETALHE."""
    base = 65 + 5 * (grupo - 16)

    def servico(prefixo: str, digito: int, tipo: TipoCaminho, nome_da_pagina: str) -> Servico:
        return _servico(
            sistema,
            f"{prefixo}{grupo}{digito}",
            tipo,
            f"integra-parcelamento__{pagina}__servicos__{nome_da_pagina}",
            base + digito - 1,
            procuracao,
        )

    return ServicosDeParcelamento(
        sistema,
        gerar_das=servico("GERARDAS", 1, TipoCaminho.EMITIR, "emite_das"),
        parcelas=servico(
            "PARCELASPARAGERAR", 2, TipoCaminho.CONSULTAR, "consulta_parcelas_impressao"
        ),
        pedidos=servico("PEDIDOSPARC", 3, TipoCaminho.CONSULTAR, "consulta_pedidos"),
        obter=servico("OBTERPARC", 4, TipoCaminho.CONSULTAR, "consulta_parcelamento"),
        detalhe=servico("DETPAGTOPARC", 5, TipoCaminho.CONSULTAR, "consulta_detalhe_pagamento"),
    )


PARCELAMENTOS: Final[dict[str, ServicosDeParcelamento]] = {
    sistema: _parcelamento(sistema, grupo, pagina, procuracao)
    for sistema, grupo, pagina, procuracao in _SISTEMAS_DE_PARCELAMENTO
}

#: Serviços com página de especificação que o Catálogo de Serviços baixado ainda não lista: tipo de caminho e
#: procuração são inferidos dos serviços do mesmo sistema, e a confirmação depende de um catálogo novo.
FORA_DO_CATALOGO: Final = frozenset({"QTQMSG64", "ANEXOSMSG65", "URLANEXOMSG66"})

#: Serviços cuja página não mostra `versaoSistema`.
SEM_VERSAO_NA_PAGINA: Final = frozenset(
    {
        "GERARDASPDF21",
        "GERARDASCODBARRA22",
        "EMITIRCCMEI121",
    }
)

SERVICOS: Final[tuple[Servico, ...]] = (
    TRANSMITIR_DECLARACAO,
    GERAR_DAS,
    CONSULTAR_DECLARACOES,
    CONSULTAR_ULTIMA_DECLARACAO,
    CONSULTAR_DECLARACAO,
    CONSULTAR_EXTRATO_DAS,
    GERAR_DAS_COBRANCA,
    GERAR_DAS_PROCESSO,
    GERAR_DAS_AVULSO,
    EFETUAR_OPCAO_REGIME,
    CONSULTAR_ANOS_REGIME,
    CONSULTAR_OPCAO_REGIME,
    CONSULTAR_RESOLUCAO_REGIME,
    TRANSMITIR_DEFIS,
    CONSULTAR_DECLARACOES_DEFIS,
    CONSULTAR_ULTIMA_DEFIS,
    CONSULTAR_DEFIS,
    OBTER_PROCURACAO,
    ENVIAR_TERMO_PROCURADOR,
    GERAR_DAS_MEI,
    GERAR_DAS_MEI_CODIGO_BARRAS,
    ATUALIZAR_BENEFICIO_MEI,
    CONSULTAR_DIVIDA_ATIVA_MEI,
    EMITIR_CCMEI,
    CONSULTAR_DADOS_CCMEI,
    CONSULTAR_SITUACAO_CCMEI,
    TRANSMITIR_DASNSIMEI,
    CONSULTAR_DASNSIMEI,
    GERAR_DAS_EXCESSO,
    CONSULTAR_PAGAMENTOS,
    EMITIR_COMPROVANTE,
    CONTAR_PAGAMENTOS,
    GERAR_DARF,
    CONSULTAR_RECEITA_SICALC,
    GERAR_DARF_CODIGO_BARRAS,
    SOLICITAR_PROTOCOLO_SITFIS,
    EMITIR_RELATORIO_SITFIS,
    LISTAR_MENSAGENS,
    DETALHAR_MENSAGEM,
    INDICADOR_NOVAS_MENSAGENS,
    QUANTIDADE_MENSAGENS,
    ANEXOS_MENSAGEM,
    URL_ANEXO,
    CONSULTAR_DTE,
    GERAR_GUIA_DCTFWEB,
    CONSULTAR_RECIBO_DCTFWEB,
    CONSULTAR_DECLARACAO_COMPLETA_DCTFWEB,
    CONSULTAR_XML_DCTFWEB,
    TRANSMITIR_DCTFWEB,
    GERAR_GUIA_ANDAMENTO_DCTFWEB,
    ENCERRAR_APURACAO_MIT,
    SITUACAO_ENCERRAMENTO_MIT,
    CONSULTAR_APURACAO_MIT,
    LISTAR_APURACOES_MIT,
    *(servico for parcelamento in PARCELAMENTOS.values() for servico in parcelamento.todos()),
)
POR_ID: Final[dict[str, Servico]] = {s.id_servico: s for s in SERVICOS}

__all__ = [
    "POR_ID",
    "SERVICOS",
    "TIMEOUT_S",
    "URL_AUTENTICACAO",
    "URL_GATEWAY",
    "Servico",
    "ServicosDeParcelamento",
    "TipoCaminho",
]
