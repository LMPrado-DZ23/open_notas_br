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
)
POR_ID: Final[dict[str, Servico]] = {s.id_servico: s for s in SERVICOS}

__all__ = [
    "POR_ID",
    "SERVICOS",
    "TIMEOUT_S",
    "URL_AUTENTICACAO",
    "URL_GATEWAY",
    "Servico",
    "TipoCaminho",
]
