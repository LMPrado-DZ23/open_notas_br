"""Endereços, tipos de caminho e serviços do Integra Contador usados pelo motor.

Cada serviço declara `idSistema`, `idServico`, `versaoSistema` e o tipo (caminho) como estão no Catálogo de
Serviços oficial (`F-IC-CATALOGO`, `doc-catalogo-de-servicos.html`) e na página de especificação do serviço
(`F-IC-DOC-PAGINAS-20261213`). `tests/test_integra_contador_cliente.py` confere cada um contra o catálogo baixado:
id inventado não passa.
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


def _pgdasd(id_servico: str, tipo: TipoCaminho, pagina: str) -> Servico:
    return Servico(
        "PGDASD", id_servico, tipo, f"pt__solucoes__integra-sn__pgdasd__servicos__{pagina}.html"
    )


TRANSMITIR_DECLARACAO = _pgdasd(
    "TRANSDECLARACAO11", TipoCaminho.DECLARAR, "entregar_declaracao_mensal_entrada"
)
GERAR_DAS = _pgdasd("GERARDAS12", TipoCaminho.EMITIR, "gerar_das")
CONSULTAR_DECLARACOES = _pgdasd(
    "CONSDECLARACAO13", TipoCaminho.CONSULTAR, "consultar_declaracao_por_ano_pa"
)
CONSULTAR_ULTIMA_DECLARACAO = _pgdasd(
    "CONSULTIMADECREC14", TipoCaminho.CONSULTAR, "consultar_ultima_declaracao_recibo"
)
CONSULTAR_DECLARACAO = _pgdasd("CONSDECREC15", TipoCaminho.CONSULTAR, "consultar_declaracao_recibo")
CONSULTAR_EXTRATO_DAS = _pgdasd("CONSEXTRATO16", TipoCaminho.CONSULTAR, "consultar_extrato_do_das")
GERAR_DAS_COBRANCA = _pgdasd("GERARDASCOBRANCA17", TipoCaminho.EMITIR, "gerar_dascobranca")
GERAR_DAS_PROCESSO = _pgdasd("GERARDASPROCESSO18", TipoCaminho.EMITIR, "gerar_dasprocesso")
GERAR_DAS_AVULSO = _pgdasd("GERARDASAVULSO19", TipoCaminho.EMITIR, "gerar_dasavulso")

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
)

__all__ = [
    "SERVICOS",
    "TIMEOUT_S",
    "URL_AUTENTICACAO",
    "URL_GATEWAY",
    "Servico",
    "TipoCaminho",
]
