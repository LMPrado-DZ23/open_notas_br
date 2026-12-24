"""PGDAS-D pelo Integra Contador: leiaute dos `dados`, conferência pelo motor do Simples e leitura das respostas.

Campos com os nomes e tipos das páginas oficiais (arquivo de páginas `F-IC-DOC-PAGINAS-20261213`):
`entregar_declaracao_mensal_entrada` (objetos Declaracao, ReceitaBrutaAnterior, FolhaSalario, NaoOptante,
Estabelecimento, Atividade, ReceitaAtividade, Isencao, Reducao, Qualificação Tributária, Exigibilidade Suspensa e
ValorDevido), `gerar_das*`, `consultar_*` e `dados_de_dominio` (códigos de tributo e atividades). Os nomes ficam em
camelCase de propósito: o objeto `declaracao` vai à Receita como veio, sem tradução que pudesse perder campo.

**Conferência pelo motor** (`app.integra_contador.conferencia_simples.valores_devidos`, ponto único e trocável): a
regra f da entrega diz que, com `indicadorComparacao`, a Receita só transmite se `valoresParaComparacao` for
exatamente igual ao que ela calcular. Cada `receitasAtividade` vira uma parcela da apuração segregada do Simples
(`atividades_pgdasd`, `app.tributario.simples_apuracao`), com o arredondamento por tributo do PGDAS-D, e o resultado
vai como valores para comparação: divergência de um centavo para a transmissão do lado da Receita (`MSG_ISN_035`), sem
efeito. O anexo é informado por quem declara e conferido com o da atividade. O que a fonte não resolve com os dados do
pedido é recusa com motivo, listada em `conferencia_simples`.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.integra_contador.identificadores import Cnpj

#: `dados_de_dominio`, "Códigos de Tributo", com o nome da coluna da partilha do motor (Anexos I a V da LC 123).
CODIGO_DO_TRIBUTO: Final[dict[str, int]] = {
    "IRPJ": 1001,
    "CSLL": 1002,
    "Cofins": 1004,
    "PIS/Pasep": 1005,
    "CPP": 1006,
    "ICMS": 1007,
    "IPI": 1008,
    "ISS": 1010,
}
#: "Campo deve ser entre 0 e 99999999.99" (`MSG_ISN_010`) e valores com no máximo 2 casas.
Valor = Annotated[Decimal, Field(ge=0, le=Decimal("99999999.99"), decimal_places=2)]
#: Período de apuração AAAAMM (o PGDAS-D 2018 vale a partir de 01/2018).
Pa = Annotated[int, Field(ge=201801, le=999912)]
Anexo = Literal["I", "II", "III", "IV", "V"]


class _Oficial(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReceitaBrutaAnterior(_Oficial):
    pa: Pa
    valorInterno: Valor
    valorExterno: Valor


class FolhaSalario(_Oficial):
    pa: Pa
    valor: Valor


class NaoOptante(_Oficial):
    esferaAdm: Literal["1", "2", "3", "4"]
    uf: Annotated[str, StringConstraints(min_length=2, max_length=2)]
    codMunicipio: Annotated[str, StringConstraints(max_length=4)]
    processo: str


class Isencao(_Oficial):
    codTributo: int
    valor: Valor
    identificador: int


class Reducao(_Oficial):
    codTributo: int
    valor: Valor
    percentualReducao: Decimal
    identificador: int


class QualificacaoTributaria(_Oficial):
    codigoTributo: int
    id: int


class ExigibilidadeSuspensa(_Oficial):
    codTributo: int
    numeroProcesso: int
    codMunicipio: str | None = None
    uf: str
    vara: str
    existeDeposito: bool
    motivo: int


class ReceitaAtividade(_Oficial):
    valor: Valor
    #: A tabela diz String; o exemplo oficial manda número (9701). Os dois passam como vieram.
    codigoOutroMunicipio: str | int | None = None
    outraUf: str | None = None
    isencoes: list[Isencao] | None = None
    reducoes: list[Reducao] | None = None
    qualificacoesTributarias: list[QualificacaoTributaria] | None = None
    exigibilidadesSuspensas: list[ExigibilidadeSuspensa] | None = None


class Atividade(_Oficial):
    idAtividade: Annotated[int, Field(ge=1, le=43)]
    valorAtividade: Annotated[Valor, Field(gt=0)]
    receitasAtividade: Annotated[list[ReceitaAtividade], Field(min_length=1)]


class Estabelecimento(_Oficial):
    cnpjCompleto: Cnpj
    atividades: list[Atividade] | None = None


class Declaracao(_Oficial):
    """Objeto `declaracao` sem `tipoDeclaracao`, que o motor preenche a partir do `tipo` pedido."""

    receitaPaCompetenciaInterno: Valor
    receitaPaCompetenciaExterno: Valor
    receitaPaCaixaInterno: Valor | None = None
    receitaPaCaixaExterno: Valor | None = None
    valorFixoIcms: Annotated[Valor, Field(gt=0)] | None = None
    valorFixoIss: Annotated[Valor, Field(gt=0)] | None = None
    receitasBrutasAnteriores: list[ReceitaBrutaAnterior] | None = None
    folhasSalario: list[FolhaSalario] | None = None
    naoOptante: NaoOptante | None = None
    estabelecimentos: Annotated[list[Estabelecimento], Field(min_length=1)]


class ValorDevido(_Oficial):
    codigoTributo: int
    valor: Valor


class TributoAvulso(_Oficial):
    """Objeto Tributo do DAS avulso (`gerar_dasavulso`)."""

    codigo: int
    valor: Valor
    codMunicipio: int | None = None
    uf: str | None = None


class ConferenciaNaoSuportada(ValueError):
    """A conferência pelo motor não cobre esta declaração; `motivo` é estável."""

    def __init__(self, motivo: str, detalhe: str) -> None:
        super().__init__(detalhe)
        self.motivo = motivo


def dados_da_entrega(
    *,
    contribuinte: str,
    pa: int,
    tipo: Literal["original", "retificadora"],
    declaracao: Declaracao,
    valores: list[ValorDevido],
    transmitir: bool,
) -> dict[str, Any]:
    """`dados` do TRANSDECLARACAO11 com comparação sempre ligada: o motor nunca transmite sem conferir."""
    corpo = declaracao.model_dump(exclude_none=True)
    return {
        "cnpjCompleto": contribuinte,
        "pa": pa,
        "indicadorTransmissao": transmitir,
        "indicadorComparacao": True,
        "declaracao": {"tipoDeclaracao": 1 if tipo == "original" else 2, **corpo},
        "valoresParaComparacao": [valor.model_dump() for valor in valores],
    }


# -- leitura das respostas --------------------------------------------------------------------------------------


class NumeroForaDoFormato(ValueError):
    """Número de declaração ou de DAS fora das 17 posições, ou que falta; a mensagem não traz o valor recebido."""


#: Objeto que cada `tipoOperacao` sempre traz no exemplo oficial do CONSDECLARACAO13; as declarações também na grafia da
#: tabela da página. DAS Avulso, Medida Judicial e Cobrança só têm o nome na tabela, sem exemplo: ficam de fora.
_OBJETO_DO_TIPO: Final[dict[str, str]] = {
    "Original": "indiceDeclaracao",
    "Declaração Original": "indiceDeclaracao",
    "Retificadora": "indiceDeclaracao",
    "Declaração Retificadora": "indiceDeclaracao",
    "Geração de DAS": "indiceDas",
}


def numero_de_17(valor: Any) -> str | None:
    """`numeroDeclaracao` e `numeroDas` são String (17) nas páginas de consulta, e só dígitos em todos os exemplos."""
    return valor if isinstance(valor, str) and re.fullmatch(r"[0-9]{17}", valor) else None


def _numeros(operacao: dict[str, Any], grupo: str, campo: str) -> set[str]:
    """Número do objeto `grupo` da operação. Sem declaração (ou sem DAS) o exemplo oficial traz `null`, nunca `{}`."""
    objeto = operacao.get(grupo)
    if objeto is None and _OBJETO_DO_TIPO.get(operacao.get("tipoOperacao", "")) != grupo:
        return set()
    numero = numero_de_17(objeto.get(campo)) if isinstance(objeto, dict) else None
    if numero is None:
        # Pular o item faria o período parecer sem ele: a original sairia por cima de uma declaração que existe.
        raise NumeroForaDoFormato(f"{grupo} do índice sem {campo} de 17 dígitos")
    return {numero}


def numeros_do_indice(dados: Any) -> tuple[set[str], set[str]]:
    """Números de declaração e de DAS do índice do CONSDECLARACAO13 (`periodo` ou `periodos`).

    Objeto presente sem número de 17 dígitos, ou que falta na operação do seu tipo, é `NumeroForaDoFormato`: o índice
    inteiro não serve de prova nem de linha de base.
    """
    if not isinstance(dados, dict):
        return set(), set()
    periodos = dados.get("periodos") or ([dados["periodo"]] if dados.get("periodo") else [])
    declaracoes: set[str] = set()
    das: set[str] = set()
    for periodo in periodos:
        for operacao in periodo.get("operacoes") or []:
            declaracoes |= _numeros(operacao, "indiceDeclaracao", "numeroDeclaracao")
            das |= _numeros(operacao, "indiceDas", "numeroDas")
    return declaracoes, das


def numero_do_das(dados: Any) -> str | None:
    """`numeroDocumento` do DAS emitido, nas 17 posições que a consulta aceita. A tabela chama o objeto de
    `detalhamento`; o exemplo, `detalhamentoDas`."""
    if not isinstance(dados, list) or not dados or not isinstance(dados[0], dict):
        return None
    detalhe = dados[0].get("detalhamento") or dados[0].get("detalhamentoDas") or {}
    return numero_de_17(detalhe.get("numeroDocumento"))


__all__ = [
    "CODIGO_DO_TRIBUTO",
    "ConferenciaNaoSuportada",
    "Declaracao",
    "NumeroForaDoFormato",
    "TributoAvulso",
    "ValorDevido",
    "dados_da_entrega",
    "numero_de_17",
    "numero_do_das",
    "numeros_do_indice",
]
