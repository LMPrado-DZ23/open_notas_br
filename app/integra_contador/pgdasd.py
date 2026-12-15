"""PGDAS-D pelo Integra Contador: leiaute dos `dados`, conferência pela prévia do Simples e leitura das respostas.

Campos com os nomes e tipos das páginas oficiais (arquivo de páginas `F-IC-DOC-PAGINAS-20261213`):
`entregar_declaracao_mensal_entrada` (objetos Declaracao, ReceitaBrutaAnterior, FolhaSalario, NaoOptante,
Estabelecimento, Atividade, ReceitaAtividade, Isencao, Reducao, Qualificação Tributária, Exigibilidade Suspensa e
ValorDevido), `gerar_das*`, `consultar_*` e `dados_de_dominio` (códigos de tributo e atividades). Os nomes ficam em
camelCase de propósito: o objeto `declaracao` vai à Receita como veio, sem tradução que pudesse perder campo.

**Conferência pela prévia** (`valores_pela_previa`): a regra f da entrega diz que, com `indicadorComparacao`, a
Receita só transmite se `valoresParaComparacao` for exatamente igual ao que ela calcular. O motor calcula com a
prévia do Simples (`app.tributario.simples_previa`, partilha por anexo) e manda o resultado como valores para
comparação: divergência de um centavo para a transmissão do lado da Receita (`MSG_ISN_035`), sem efeito. O anexo de
cada atividade é informado por quem declara — o motor não o deduz (mesma regra da prévia). Recusa, com motivo, o que
a prévia não cobre com fonte: receita externa, regime de caixa, valor fixo, não optante, isenção, redução,
qualificação ou exigibilidade suspensa, atividade com substituição tributária, retenção ou tributação monofásica, e
tributo sem código no domínio do PGDAS-D (CBS e IBS de 2027 em diante).
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.tributario.simples_previa import calcular_previa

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
#: `dados_de_dominio`, "Atividades": a descrição diz "Com substituição tributária/tributação monofásica" (2, 5),
#: "com retenção/substituição tributária de ISS" (12, 15, 18, 21, 24, 27, 42) ou "com substituição tributária de
#: ICMS" (35, 37). A prévia não segrega essas receitas (`FONTE_SEGREGACAO` do motor).
ATIVIDADES_COM_SUBSTITUICAO: Final = frozenset({2, 5, 12, 15, 18, 21, 24, 27, 35, 37, 42})
#: Atividades "para o exterior" no mesmo domínio: a prévia não trata a receita de exportação.
ATIVIDADES_EXTERIOR: Final = frozenset({3, 6, 8, 28, 29, 30, 31, 32, 33, 38, 39, 43})

#: "Campo deve ser entre 0 e 99999999.99" (`MSG_ISN_010`) e valores com no máximo 2 casas.
Valor = Annotated[Decimal, Field(ge=0, le=Decimal("99999999.99"), decimal_places=2)]
Cnpj = Annotated[str, StringConstraints(pattern=r"^[0-9A-Z]{12}[0-9]{2}$")]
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
    """A prévia não cobre esta declaração com fonte; `motivo` é estável."""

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


def valores_pela_previa(
    *, pa: int, declaracao: Declaracao, rbt12: Decimal, anexos: dict[int, Anexo]
) -> list[ValorDevido]:
    """Valores devidos por código de tributo, pela prévia do Simples somada por anexo.

    Erros da prévia (`ErroSimples`: anexo, faixa, teto, vigência) sobem como vieram; o resto do que a prévia não
    cobre é `ConferenciaNaoSuportada`.
    """
    _recusar_fora_da_previa(declaracao)
    receita_por_anexo: dict[str, Decimal] = defaultdict(Decimal)
    substituicao: dict[str, bool] = defaultdict(bool)
    for estabelecimento in declaracao.estabelecimentos:
        for atividade in estabelecimento.atividades or []:
            _recusar_atividade(atividade)
            if atividade.idAtividade not in anexos:
                raise ConferenciaNaoSuportada(
                    "ANEXO_NAO_INFORMADO",
                    f"anexo da atividade {atividade.idAtividade} não informado em conferencia.anexos",
                )
            anexo = anexos[atividade.idAtividade]
            receita_por_anexo[anexo] += atividade.valorAtividade
            substituicao[anexo] |= atividade.idAtividade in ATIVIDADES_COM_SUBSTITUICAO
    competencia = f"{str(pa)[:4]}-{str(pa)[4:]}"
    por_codigo: dict[int, Decimal] = defaultdict(Decimal)
    for grupo, receita in sorted(receita_por_anexo.items()):
        previa = calcular_previa(
            anexo=grupo,
            competencia=competencia,
            rbt12=rbt12,
            receita_mes=receita,
            substituicao_tributaria=substituicao[grupo],
        )
        for parte in previa.partilha:
            if parte.tributo not in CODIGO_DO_TRIBUTO:
                raise ConferenciaNaoSuportada(
                    "TRIBUTO_SEM_CODIGO_NO_PGDASD",
                    f"a partilha de {competencia} tem {parte.tributo}, que o domínio de tributos do PGDAS-D no "
                    "Integra Contador (dados_de_dominio, changelog de 2026-11-03) não tem",
                )
            por_codigo[CODIGO_DO_TRIBUTO[parte.tributo]] += parte.valor
    return [
        ValorDevido(codigoTributo=codigo, valor=valor)
        for codigo, valor in sorted(por_codigo.items())
        if valor > 0
    ]


def _recusar_fora_da_previa(declaracao: Declaracao) -> None:
    fora = {
        "RECEITA_EXTERNA": declaracao.receitaPaCompetenciaExterno > 0,
        "REGIME_DE_CAIXA": declaracao.receitaPaCaixaInterno is not None
        or declaracao.receitaPaCaixaExterno is not None,
        "VALOR_FIXO": declaracao.valorFixoIcms is not None or declaracao.valorFixoIss is not None,
        "NAO_OPTANTE": declaracao.naoOptante is not None,
    }
    for motivo, presente in fora.items():
        if presente:
            raise ConferenciaNaoSuportada(motivo, f"a prévia do Simples não cobre {motivo.lower()}")


def _recusar_atividade(atividade: Atividade) -> None:
    if atividade.idAtividade in ATIVIDADES_EXTERIOR:
        raise ConferenciaNaoSuportada(
            "RECEITA_EXTERNA", f"atividade {atividade.idAtividade} é para o exterior"
        )
    for receita in atividade.receitasAtividade:
        if (
            receita.isencoes
            or receita.reducoes
            or receita.qualificacoesTributarias
            or receita.exigibilidadesSuspensas
        ):
            raise ConferenciaNaoSuportada(
                "QUALIFICACAO_TRIBUTARIA",
                f"atividade {atividade.idAtividade} com isenção, redução, qualificação ou exigibilidade "
                "suspensa",
            )


# -- leitura das respostas --------------------------------------------------------------------------------------


def numeros_do_indice(dados: Any) -> tuple[set[str], set[str]]:
    """Números de declaração e de DAS do índice do CONSDECLARACAO13 (`periodo` ou `periodos`)."""
    if not isinstance(dados, dict):
        return set(), set()
    periodos = dados.get("periodos") or ([dados["periodo"]] if dados.get("periodo") else [])
    declaracoes: set[str] = set()
    das: set[str] = set()
    for periodo in periodos:
        for operacao in periodo.get("operacoes") or []:
            indice_declaracao = operacao.get("indiceDeclaracao") or {}
            indice_das = operacao.get("indiceDas") or {}
            if indice_declaracao.get("numeroDeclaracao"):
                declaracoes.add(str(indice_declaracao["numeroDeclaracao"]))
            if indice_das.get("numeroDas"):
                das.add(str(indice_das["numeroDas"]))
    return declaracoes, das


def numero_do_das(dados: Any) -> str | None:
    """`numeroDocumento` do DAS emitido. A tabela chama o objeto de `detalhamento`; o exemplo, `detalhamentoDas`."""
    if not isinstance(dados, list) or not dados or not isinstance(dados[0], dict):
        return None
    detalhe = dados[0].get("detalhamento") or dados[0].get("detalhamentoDas") or {}
    numero = detalhe.get("numeroDocumento")
    return str(numero) if numero else None


__all__ = [
    "CODIGO_DO_TRIBUTO",
    "ConferenciaNaoSuportada",
    "Declaracao",
    "TributoAvulso",
    "ValorDevido",
    "dados_da_entrega",
    "numero_do_das",
    "numeros_do_indice",
    "valores_pela_previa",
]
