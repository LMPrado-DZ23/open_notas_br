"""Receita segregada do Simples Nacional: o que o consumidor declara no mês, e o que cada qualificação alcança.

É o contrato de entrada da apuração (`simples_apuracao`) e o que o conector do PGDAS-D vai preencher depois: os
grupos de atividade e as qualificações são os do manual do PGDAS-D (6.5 e 6.6) e do art. 25 da Resolução CGSN
140/2018. Nada aqui importa do conector. Regras, vigências e fontes: ADR 0044.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Final

from app.tributario.simples import SimplesInvalido, dinheiro_de

ZERO: Final = Decimal("0.00")
R140: Final = "Res. CGSN 140/2018"
LC123: Final = "LC 123/2006"


class AtividadeSimples(StrEnum):
    """Grupos de receita do art. 25, §1º, da Res. CGSN 140/2018, como o PGDAS-D os pede."""

    REVENDA = "revenda"
    INDUSTRIA = "industria"
    SERVICO_ANEXO_III = "servico_anexo_iii"
    SERVICO_ANEXO_IV = "servico_anexo_iv"
    SERVICO_FATOR_R = "servico_fator_r"
    LOCACAO_BENS_MOVEIS = "locacao_bens_moveis"
    ESCRITORIO_CONTABIL_ISS_FIXO = "escritorio_contabil_iss_fixo"
    TRANSPORTE_INTERMUNICIPAL = "transporte_intermunicipal"
    COMUNICACAO = "comunicacao"
    IPI_E_ISS = "ipi_e_iss"
    #: Bem material com IBS e CBS e sem ICMS; serviço ou bem imaterial com IBS e CBS e sem ISS nem ICMS (de 2027
    #: em diante; art. 25, §1º, I-A e X, da Res. CGSN 190/2026 e LC 227/2026, art. 169).
    BENS_SEM_ICMS = "bens_sem_icms"
    SERVICO_SEM_ISS = "servico_sem_iss"


FUNDAMENTO_ATIVIDADE: Final[dict[AtividadeSimples, str]] = {
    AtividadeSimples.REVENDA: "art. 25, §1º, I",
    AtividadeSimples.INDUSTRIA: "art. 25, §1º, II",
    AtividadeSimples.SERVICO_ANEXO_III: "art. 25, §1º, III",
    AtividadeSimples.SERVICO_ANEXO_IV: "art. 25, §1º, IV",
    AtividadeSimples.SERVICO_FATOR_R: "art. 25, §1º, V, e art. 26",
    AtividadeSimples.LOCACAO_BENS_MOVEIS: "art. 25, §1º, VI: Anexo III sem o ISS",
    AtividadeSimples.ESCRITORIO_CONTABIL_ISS_FIXO: (
        "art. 25, §1º, VIII: Anexo III sem o ISS, pago em valor fixo ao Município"
    ),
    AtividadeSimples.TRANSPORTE_INTERMUNICIPAL: "art. 25, §1º, IX: Anexo III sem o ISS, com o ICMS do Anexo I",
    AtividadeSimples.COMUNICACAO: "art. 25, §1º, IX: Anexo III sem o ISS, com o ICMS do Anexo I",
    AtividadeSimples.IPI_E_ISS: "art. 25, §1º, VII: Anexo II sem o ICMS, com o ISS do Anexo III",
    AtividadeSimples.BENS_SEM_ICMS: "art. 25, §1º, I-A: Anexo I sem o ICMS",
    AtividadeSimples.SERVICO_SEM_ISS: "art. 25, §1º, X: Anexo III sem o ISS",
}
ATIVIDADES_DE_2027: Final = frozenset(
    {AtividadeSimples.BENS_SEM_ICMS, AtividadeSimples.SERVICO_SEM_ISS}
)
#: Venda de mercadoria ou bem material: a exportação não se reparte por tributo (art. 25, §4º-B, é de serviço).
DE_BENS: Final = frozenset(
    {
        AtividadeSimples.REVENDA,
        AtividadeSimples.INDUSTRIA,
        AtividadeSimples.BENS_SEM_ICMS,
    }
)
COM_ICMS_DO_ANEXO_I: Final = frozenset(
    {AtividadeSimples.TRANSPORTE_INTERMUNICIPAL, AtividadeSimples.COMUNICACAO}
)
SEM_ISS: Final = COM_ICMS_DO_ANEXO_I | {
    AtividadeSimples.LOCACAO_BENS_MOVEIS,
    AtividadeSimples.ESCRITORIO_CONTABIL_ISS_FIXO,
    AtividadeSimples.SERVICO_SEM_ISS,
}


class TipoQualificacao(StrEnum):
    SUBSTITUICAO_TRIBUTARIA = "substituicao_tributaria"
    ANTECIPACAO_ENCERRAMENTO = "antecipacao_encerramento"
    MONOFASICA = "monofasica"
    RETENCAO = "retencao"
    IMUNIDADE = "imunidade"
    ISENCAO = "isencao"
    REDUCAO = "reducao"
    ISENCAO_CESTA_BASICA = "isencao_cesta_basica"
    REDUCAO_CESTA_BASICA = "reducao_cesta_basica"
    VALOR_FIXO = "valor_fixo"
    EXIGIBILIDADE_SUSPENSA = "exigibilidade_suspensa"
    LANCAMENTO_OFICIO = "lancamento_oficio"


_T = TipoQualificacao
_CONCENTRADOS: Final = frozenset({"PIS/Pasep", "Cofins", "CBS", "IBS", "ICMS"})
#: Tributos que cada qualificação alcança (`None`: qualquer um da atividade) e o fundamento.
QUALIFICACOES: Final[dict[TipoQualificacao, tuple[frozenset[str] | None, str]]] = {
    _T.SUBSTITUICAO_TRIBUTARIA: (
        _CONCENTRADOS,
        f"{R140}, art. 25, §6º e §8º, I; {LC123}, art. 18, §4º-A, I",
    ),
    _T.ANTECIPACAO_ENCERRAMENTO: (
        frozenset({"ICMS", "CBS", "IBS"}),
        f"{R140}, art. 25, §8º, I; {LC123}, art. 18, §4º-A, I",
    ),
    _T.MONOFASICA: (
        _CONCENTRADOS,
        f"{R140}, art. 25, §6º; {LC123}, art. 13, §1º, XIII, a, e art. 18, §4º-A, I",
    ),
    _T.RETENCAO: (frozenset({"ISS"}), f"{R140}, art. 25, §9º, II, e art. 27"),
    _T.IMUNIDADE: (frozenset({"ICMS", "IPI", "ISS", "IBS", "CBS"}), f"{R140}, art. 30"),
    _T.ISENCAO: (frozenset({"ICMS", "ISS"}), f"{R140}, art. 35, I"),
    _T.REDUCAO: (frozenset({"ICMS", "ISS"}), f"{R140}, art. 35, II"),
    _T.ISENCAO_CESTA_BASICA: (frozenset({"ICMS"}), f"{R140}, art. 36, I"),
    _T.REDUCAO_CESTA_BASICA: (frozenset({"ICMS"}), f"{R140}, art. 36, II"),
    _T.VALOR_FIXO: (frozenset({"ICMS", "ISS"}), f"{R140}, art. 33"),
    _T.EXIGIBILIDADE_SUSPENSA: (None, "manual do PGDAS-D, item 6.6.5"),
    _T.LANCAMENTO_OFICIO: (None, "manual do PGDAS-D, item 6.6.7"),
}
REDUCOES: Final = frozenset({_T.REDUCAO, _T.REDUCAO_CESTA_BASICA})
#: Serviços em que a lei admite ISS abaixo de 2% (LC 116/2003, art. 8º-A, §1º).
SUBITENS_SEM_PISO: Final = frozenset({"7.02", "7.05", "16.01"})
#: Item de 1 a 40, com ou sem o zero à esquerda, e subitem com dois dígitos ("7.02" ou "07.02"). Dígito de subitem
#: solto é recusa: "16.1" tanto pode ser 16.01 quanto 16.10. O esquema da rota usa este mesmo padrão.
PADRAO_SUBITEM_LC116: Final = r"^(0?[1-9]|[1-3][0-9]|40)\.(0[1-9]|[1-9][0-9])$"


def normalizar_subitem(texto: str) -> str:
    """Subitem da lista da LC 116/2003 sem o zero à esquerda do item, a forma de `SUBITENS_SEM_PISO`."""
    if re.fullmatch(PADRAO_SUBITEM_LC116.strip("^$"), texto) is None:
        raise SimplesInvalido(
            f"subitem_lc116 {texto!r}: informe item de 1 a 40 e subitem com dois dígitos, como 7.02 ou 07.02",
            codigo="SIMPLES_SUBITEM_INVALIDO",
        )
    return texto.removeprefix("0")


class RegimeReceita(StrEnum):
    COMPETENCIA = "competencia"
    CAIXA = "caixa"


@dataclass(frozen=True, slots=True)
class Qualificacao:
    tributo: str
    tipo: TipoQualificacao
    #: Percentual de redução concedido pelo ente (só nas reduções).
    percentual_reducao: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ParcelaReceita:
    """Receita de uma atividade com a mesma qualificação, já líquida de cancelamento, devolução e desconto.

    De 2027 em diante também sem o IBS e a CBS do regime regular (Res. CGSN 140/2018, art. 2º, §5º, VIII).
    """

    atividade: AtividadeSimples
    receita: Decimal
    exportacao: bool = False
    #: Exportação de serviço que a lei de um tributo não reconhece: ele continua devido (art. 25, §4º-B, 2027).
    exportacao_exceto: tuple[str, ...] = ()
    qualificacoes: tuple[Qualificacao, ...] = ()
    #: Município (IBGE) a que o ISS é devido; padrão, o do estabelecimento.
    municipio_iss: str | None = None
    #: UF a que o ICMS é devido (transporte e comunicação); padrão, a do estabelecimento.
    uf_icms: str | None = None
    subitem_lc116: str | None = None
    #: Produto com o IPI mantido (ADCT, art. 126, III, a): de 2027 em diante segue no Anexo II.
    ipi_mantido: bool = False
    #: Contratação pela administração pública (Res. CGSN 196/2026, art. 25-A): só identifica.
    contratante_publico: bool = False

    def __post_init__(self) -> None:
        """O subitem fica numa escrita só aqui, e vale para quem chama o motor sem passar pelo esquema da rota."""
        if self.subitem_lc116 is not None:
            object.__setattr__(self, "subitem_lc116", normalizar_subitem(self.subitem_lc116))


@dataclass(frozen=True, slots=True)
class Estabelecimento:
    identificador: str
    uf: str
    municipio: str
    parcelas: tuple[ParcelaReceita, ...] = ()


@dataclass(frozen=True, slots=True)
class Folha:
    """Folha do mês para o Fator R (Res. CGSN 140/2018, art. 26, §§1º a 3º); aluguel e lucro distribuído não entram."""

    remuneracoes: Decimal
    pro_labore: Decimal
    decimo_terceiro: Decimal
    cpp_recolhida: Decimal
    fgts_recolhido: Decimal

    def total(self) -> Decimal:
        partes = {
            "remunerações": self.remuneracoes,
            "pró-labore": self.pro_labore,
            "décimo terceiro": self.decimo_terceiro,
            "CPP recolhida": self.cpp_recolhida,
            "FGTS recolhido": self.fgts_recolhido,
        }
        return sum((dinheiro(valor, f"folha: {nome}") for nome, valor in partes.items()), ZERO)


@dataclass(frozen=True, slots=True)
class MesAnterior:
    """Receita de competência de um mês anterior ao PA, com a folha quando houver."""

    competencia: str
    receita_interna: Decimal
    receita_externa: Decimal
    folha: Folha | None = None


@dataclass(frozen=True, slots=True)
class Apuracao:
    """O mês declarado. `receita_*` é sempre a de competência; no regime de caixa, `recebida_*` é a base."""

    competencia: str
    inicio_atividade: date
    receita_interna: Decimal
    receita_externa: Decimal
    estabelecimentos: tuple[Estabelecimento, ...]
    historico: tuple[MesAnterior, ...] = ()
    #: Folha do próprio mês, usada só no mês de início de atividade.
    folha_do_mes: Folha | None = None
    regime: RegimeReceita = RegimeReceita.COMPETENCIA
    recebida_interna: Decimal | None = None
    recebida_externa: Decimal | None = None
    #: Caixa no PA 12/2026: declara que os valores a receber em 31/12/2026 já estão na base (art. 144-C).
    a_receber_integrado: bool = False
    valor_fixo_icms: Decimal | None = None
    valor_fixo_iss: Decimal | None = None
    #: IBS e CBS apurados pelo regime regular (LC 123/2006, art. 13, §9º), de 2027 em diante.
    ibs_cbs_regime_regular: bool = False


def dinheiro(valor: Decimal, rotulo: str) -> Decimal:
    """Reais com duas casas e não negativos."""
    convertido = dinheiro_de(valor, rotulo=rotulo)
    if convertido < 0:
        raise SimplesInvalido(f"{rotulo} não pode ser negativo: {convertido}")
    return convertido
