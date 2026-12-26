"""Apuração do mês no Simples Nacional com a receita segregada, por estabelecimento, atividade e tributo.

O consumidor envia o mês (`simples_receita.Apuracao`) e o histórico mensal de receita e folha; o módulo acha RBT12,
receita do ano e do ano anterior, Fator R, sublimite e limite, e devolve o valor de cada tributo por parcela, com
memória e fundamento. Regras, vigências e o que falta de fonte: ADR 0044.

Nada é presumido: a soma das parcelas fecha com a receita do mês ou o pedido é recusado; mês faltando no histórico é
recusa com a lista; folha faltando deixa **pendente** só a parcela que depende do Fator R, e os totais ficam nulos.

Dinheiro: o percentual efetivo é fração exata e o valor de cada tributo arredonda ao centavo uma vez por trecho da
parcela; o total é a soma (manual do PGDAS-D, cap. 12).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Final

from app.core.ufs import UfDesconhecida, sigla_de, siglas
from app.tributario import incidencia
from app.tributario.simples import (
    CENTAVO,
    NaoSuportado,
    SimplesInvalido,
    arredondar,
    arredondar_centavo,
    decimal_da_fracao,
)
from app.tributario.simples_previa import Fonte, TabelaSimples, competencia_de, tabela_vigente
from app.tributario.simples_receita import (
    ATIVIDADES_DE_2027,
    COM_ICMS_DO_ANEXO_I,
    DE_BENS,
    FUNDAMENTO_ATIVIDADE,
    LC123,
    QUALIFICACOES,
    R140,
    REDUCOES,
    SEM_ISS,
    SUBITENS_SEM_PISO,
    ZERO,
    Apuracao,
    AtividadeSimples,
    Estabelecimento,
    MesAnterior,
    ParcelaReceita,
    Qualificacao,
    RegimeReceita,
    TipoQualificacao,
    dinheiro,
)
from app.tributario.simples_regras import (
    AVISO_EXCEDENTE_SEM_ISS,
    LIMITE_ANUAL,
    LOCAIS,
    SUBLIMITE_OBRIGATORIO,
    FatorR,
    Percentuais,
    Situacao,
    Trecho,
    anualizar,
    aviso_da_transicao,
    fator_r,
    fator_r_do_inicio,
    janela_da_receita,
    percentuais_efetivos,
    situacao_do_teto,
    somar_meses,
    sublimite_da_uf,
    texto_pct,
    trechos_do_mes,
)

PISO_ISS: Final = Fraction(2)
REDUCAO_MAXIMA_ISS: Final = Decimal("60")
LIMITE_VALOR_FIXO: Final = Decimal("360000.00")
#: Fim do regime de caixa: não acompanha o adiamento da incidência. A Res. CGSN 140/2018 (art. 144-C, na redação da
#: 196/2026) já manda integrar em 12/2026 o que falta receber, e nenhum ato o alterou.
FIM_DO_CAIXA: Final = date(2027, 1, 1)
REGRA_ARREDONDAMENTO: Final = (
    "percentual efetivo de cada tributo em fração exata; valor do tributo arredondado ao centavo (ROUND_HALF_UP) por "
    "trecho da parcela; total é a soma dos tributos (manual do PGDAS-D de 13/11/2026, cap. 12; com CBS e IBS devidos, Res. "
    "CGSN 140/2018, art. 45-A, que fixa em R$ 0,01 o tributo maior que zero que arredondaria a zero)"
)
_T = TipoQualificacao
_DA_EXPORTACAO: Final = {
    False: (frozenset({"Cofins", "PIS/Pasep", "IPI", "ICMS", "ISS"}), f"{R140}, art. 25, §3º"),
    True: (
        frozenset({"CBS", "IBS", "IPI", "ICMS", "ISS"}),
        f"{LC123}, art. 18, §§14 e 14-A (redação da LC 214/2025)",
    ),
}

FONTES_DAS_REGRAS: Final = (
    Fonte(
        "Resolução CGSN 140/2018, texto consolidado até a 198/2026",
        "arts. 2º, 3º, 9º, 12, 16, 21 a 26, 30 a 36 e 144-C",
        "sources/oficiais/motor-tributario-2-2026-12-13/resolucao-cgsn-140-2018-vigente.json",
        "65a0fb7732b77baf60b5e33c407949339f5559421886151e426449281eaa9608",
    ),
    Fonte(
        "Manual do PGDAS-D e Defis de 13/11/2026",
        "itens 6.6, 8.1 a 8.4 e capítulo 12 (exemplos de cálculo)",
        "sources/oficiais/simples-completo-2026-12-17/manual-pgdas-d-2018-2026-v20261113.pdf",
        "1786a9badcd6676567b8a2ce27c6f11466b3abaf1ea1330a27eef31ec013119f",
    ),
)
_ANEXO_XII: Final = Fonte(
    "Resolução CGSN 140/2018, Anexo XII",
    "sublimites adotados por estado, 2018 a 2020",
    "sources/oficiais/simples-completo-2026-12-17/anexos/resolucao-cgsn-140-XII.pdf",
    "6c612853ebb78bc26e3001781b8c3b296ab17ff4e089777ed3f4605702424d4a",
)
FONTES_DO_SUBLIMITE: Final = {
    2018: _ANEXO_XII,
    2019: _ANEXO_XII,
    2020: _ANEXO_XII,
    2025: Fonte(
        "Notícia do Portal do Simples Nacional: sublimite para 2025 (Portaria CGSN 49/2024)",
        "R$ 3.600.000,00 em todos os Estados e no Distrito Federal",
        "sources/oficiais/simples-completo-2026-12-17/noticia-sublimite-2025.html",
        "5e9a7aab46e7a702f86f7a0c8fefef755720c62edcd0fc597b33e065560a636a",
    ),
    2026: Fonte(
        "Notícia do Portal do Simples Nacional: sublimite para 2026 (Portaria CGSN 54/2025)",
        "R$ 3.600.000,00 em todos os Estados e no Distrito Federal",
        "sources/oficiais/simples-completo-2026-12-17/noticia-sublimite-2026.html",
        "57f5d04490b934017f0191a6ccea0001b7dc0dc49fa11984dd4fddb58e5c8444",
    ),
}
FONTES_DE_2027: Final = (
    Fonte(
        "Resolução CGSN 190/2026",
        "art. 1º (efeitos em 01/01/2027): arts. 9º, 12, 16, 21 a 26, 36 e 45-A da Resolução CGSN 140/2018",
        "sources/oficiais/simples-completo-2026-12-17/resolucao-cgsn-190-2026-vigente.json",
        "edef1d8b544426c98d8f7859e5fde66fa6cc746dbc6373e002bb026a3977aeee",
    ),
    Fonte(
        "Resolução CGSN 196/2026",
        "art. 2º (efeitos em 01/01/2027): art. 21, III, e art. 25-A da Resolução CGSN 140/2018",
        "sources/oficiais/simples-completo-2026-12-17/resolucao-cgsn-196-2026-vigente.json",
        "b6e06ae2661e0e61004021c25c3aa4c76c7afd9d7df5c7e1f4141b3ae2c098f0",
    ),
    Fonte(
        "LC 227/2026",
        "art. 169 (art. 18, §4º, VIII e IX, da LC 123/2006) e art. 181, IV, d (fim do inciso VI em 2033)",
        "sources/oficiais/simples-completo-2026-12-17/lcp227-2026.htm",
        "25cb77d5ef243b67c25c9e54d57791b9295ddf75c16877c46f06aa39d4937c77",
    ),
)


class Excluida(SimplesInvalido):
    """A empresa já está fora do regime nesta competência: não existe DAS a calcular."""

    codigo_padrao = "SIMPLES_EXCLUIDA_PELO_LIMITE"


class SituacaoTributo(StrEnum):
    DEVIDO = "devido"
    SUSPENSO = "suspenso"
    FORA_DO_DAS = "fora_do_das"


@dataclass(frozen=True, slots=True)
class TributoDaParcela:
    tributo: str
    situacao: SituacaoTributo
    #: Percentual sobre a receita da parcela, 6 casas, só para exibir; nulo quando o tributo não é calculado.
    percentual_efetivo: Decimal | None
    valor: Decimal | None
    fundamento: str
    #: Antes de arredondar: decide onde entra o centavo mínimo do art. 45-A, §2º.
    valor_exato: Fraction = Fraction(0)


@dataclass(frozen=True, slots=True)
class ParcelaApurada:
    estabelecimento: str
    uf: str
    atividade: AtividadeSimples
    exportacao: bool
    receita: Decimal
    contratante_publico: bool
    passos: tuple[str, ...]
    #: Os campos abaixo ficam nulos enquanto o Fator R estiver pendente.
    anexo: str | None = None
    faixa: int | None = None
    aliquota_efetiva: Decimal | None = None
    #: Soma dos percentuais efetivos dos tributos no DAS (com os suspensos), ponderada pelos trechos: a que multiplica a
    #: receita. `valor` é a soma de cada tributo arredondado ao centavo, e por isso pode diferir de receita x aplicada.
    aliquota_aplicada: Decimal | None = None
    aliquota_aplicada_exata: Decimal | None = None
    valor: Decimal | None = None
    tributos: tuple[TributoDaParcela, ...] = ()


@dataclass(frozen=True, slots=True)
class Acompanhamento:
    """Posição diante de um teto (`limite` ou `sublimite`), com a data em que o excesso produz efeito."""

    teto: str
    uf: str | None
    mercado: str
    valor_teto: Decimal
    acumulado: Decimal
    excesso_no_mes: Decimal
    inicio_efeito: date | None
    vigente: bool
    motivo: str
    fundamento: str


@dataclass(frozen=True, slots=True)
class ReceitaAcumulada:
    mercado: str
    janela: tuple[str, ...]
    #: Nula nos dois primeiros meses de atividade com CBS e IBS devidos (1ª faixa, sem RBT12).
    rbt12: Decimal | None
    proporcionalizada: bool
    rba: Decimal
    rbaa: Decimal


@dataclass(frozen=True, slots=True)
class TotalTributo:
    tributo: str
    devido: Decimal
    suspenso: Decimal


@dataclass(frozen=True, slots=True)
class Destino:
    """Ente que recebe ICMS ou ISS do DAS."""

    tributo: str
    uf: str
    municipio: str | None
    valor: Decimal


@dataclass(frozen=True, slots=True)
class Pendencia:
    codigo: str
    motivo: str
    estabelecimento: str


@dataclass(frozen=True, slots=True)
class ResultadoApuracao:
    competencia: str
    regime: RegimeReceita
    #: `calculada` ou `pendente` (com pendência, os totais são nulos).
    situacao: str
    receitas: tuple[ReceitaAcumulada, ...]
    fator_r: FatorR | None
    limites: tuple[Acompanhamento, ...]
    parcelas: tuple[ParcelaApurada, ...]
    receita_por_estabelecimento: dict[str, Decimal]
    total_por_tributo: tuple[TotalTributo, ...]
    destinos: tuple[Destino, ...]
    valor_devido: Decimal | None
    valor_suspenso: Decimal | None
    pendencias: tuple[Pendencia, ...]
    avisos: tuple[str, ...]
    versao_regra: str
    vigencia_inicio: date
    vigencia_fim_exclusivo: date | None
    fontes: tuple[Fonte, ...]
    regra_arredondamento: str = REGRA_ARREDONDAMENTO


def _recusa(codigo: str, mensagem: str) -> SimplesInvalido:
    return SimplesInvalido(mensagem, codigo=codigo)


def _sem_fonte(codigo: str, mensagem: str, falta: str) -> NaoSuportado:
    return NaoSuportado(f"não suportado: {mensagem} ({falta})", codigo=codigo, fonte_faltante=falta)


def _mercado(exportacao: bool) -> str:
    return "externo" if exportacao else "interno"


@dataclass(slots=True)
class _Mes:
    """Entrada conferida e o que se deriva do histórico. As chaves `bool` são o mercado (`True` = exportação)."""

    entrada: Apuracao
    pa: date
    inicio: date
    tabela: TabelaSimples
    reforma: bool
    janela: tuple[date, ...]
    receitas: dict[bool, Decimal]
    historico: dict[date, MesAnterior] = field(default_factory=dict)
    limite: dict[bool, Situacao] = field(default_factory=dict)
    avisos: list[str] = field(default_factory=list)
    #: RBT12 já apurada por quem chama (`apurar_avulsa`), no lugar da soma do histórico.
    rbt12_informada: Decimal | None = None

    def do_mes(self, mes: date, exportacao: bool) -> Decimal:
        if mes == self.pa:
            return self.receitas[exportacao]
        anterior = self.historico[mes]
        return anterior.receita_externa if exportacao else anterior.receita_interna

    def rbt12(self, exportacao: bool) -> Fraction | None:
        if self.rbt12_informada is not None:
            return Fraction(self.rbt12_informada)
        if not self.janela:
            return None
        soma = sum((self.do_mes(mes, exportacao) for mes in self.janela), ZERO)
        return anualizar(soma, len(self.janela))

    def do_ano(self, exportacao: bool) -> list[tuple[date, Decimal]]:
        """Receita de cada mês do ano, do primeiro com atividade ao PA."""
        primeiro = max(date(self.pa.year, 1, 1), self.inicio.replace(day=1))
        meses = (somar_meses(primeiro, i) for i in range(self.pa.month - primeiro.month + 1))
        return [(mes, self.do_mes(mes, exportacao)) for mes in meses]

    def do_ano_anterior(self, exportacao: bool) -> Decimal:
        meses = (mes for mes in self.historico if mes.year == self.pa.year - 1)
        return sum((self.do_mes(mes, exportacao) for mes in meses), ZERO)

    def situacao(self, teto_anual: Decimal, exportacao: bool) -> Situacao:
        return situacao_do_teto(
            teto_anual,
            competencia=self.pa,
            inicio=self.inicio,
            no_ano=self.do_ano(exportacao),
            ano_anterior=self.do_ano_anterior(exportacao),
        )


@dataclass(frozen=True, slots=True)
class _SublimiteUf:
    anual: Decimal
    situacoes: dict[bool, Situacao]

    @property
    def impedido(self) -> bool:
        """Excesso em qualquer mercado impede os dois (manual do PGDAS-D, 8.4)."""
        return any(situacao.vigente for situacao in self.situacoes.values())


# ------------------------------------------------------------------------------- conferência da entrada


def _abrir_mes(entrada: Apuracao) -> _Mes:
    pa = competencia_de(entrada.competencia)
    tabela = tabela_vigente(pa)
    inicio = entrada.inicio_atividade
    if inicio.replace(day=1) > pa:
        raise _recusa(
            "SIMPLES_INICIO_DEPOIS_DA_COMPETENCIA",
            f"início de atividade {inicio} posterior à competência {entrada.competencia}",
        )
    mes = _Mes(
        entrada=entrada,
        pa=pa,
        inicio=inicio,
        tabela=tabela,
        reforma=incidencia.ha_incidencia(pa),
        janela=janela_da_receita(pa, inicio),
        receitas={
            False: dinheiro(entrada.receita_interna, "receita interna do mês"),
            True: dinheiro(entrada.receita_externa, "receita de exportação do mês"),
        },
    )
    if entrada.ibs_cbs_regime_regular and not mes.reforma:
        raise _recusa(
            "SIMPLES_CAMPO_DE_2027",
            f"ibs_cbs_regime_regular só existe de {incidencia.INICIO_DA_INCIDENCIA:%m/%Y} em diante",
        )
    for anterior in entrada.historico:
        quando = competencia_de(anterior.competencia)
        if quando in mes.historico or not inicio.replace(day=1) <= quando < pa:
            raise _recusa(
                "SIMPLES_HISTORICO_INVALIDO",
                f"histórico: {anterior.competencia} repetido, anterior ao início de atividade ou não anterior ao PA",
            )
        dinheiro(anterior.receita_interna, f"receita interna de {anterior.competencia}")
        dinheiro(anterior.receita_externa, f"receita de exportação de {anterior.competencia}")
        mes.historico[quando] = anterior
    _exigir_historico(mes)
    return mes


def _exigir_historico(mes: _Mes) -> None:
    """Meses da RBT12, do ano e do ano anterior, desde o início de atividade. Falta de mês nunca vira zero."""
    atual = max(min(date(mes.pa.year - 1, 1, 1), *mes.janela, mes.pa), mes.inicio.replace(day=1))
    faltam = []
    while atual < mes.pa:
        if atual not in mes.historico:
            faltam.append(f"{atual:%Y-%m}")
        atual = somar_meses(atual, 1)
    if faltam:
        raise _recusa(
            "SIMPLES_HISTORICO_INCOMPLETO",
            f"falta a receita de {', '.join(faltam)} (mês sem receita vai com zero declarado)",
        )


def _base_de_calculo(mes: _Mes) -> dict[bool, Decimal]:
    """Base por mercado: a receita do mês ou, no regime de caixa, a recebida."""
    entrada = mes.entrada
    if entrada.regime is RegimeReceita.COMPETENCIA:
        if entrada.recebida_interna is not None or entrada.recebida_externa is not None:
            raise _recusa(
                "SIMPLES_RECEBIDA_FORA_DO_CAIXA", "receita recebida só vale no regime de caixa"
            )
        return mes.receitas
    if mes.pa >= FIM_DO_CAIXA:
        raise _recusa(
            "SIMPLES_CAIXA_EXTINTO",
            f"o regime de caixa acabou em 01/01/2027 ({LC123}, art. 18, §3º, na redação da LC 214/2025; {R140}, art. 144-C, que "
            "integra em 12/2026 o que faltava receber); o adiamento da CBS e do IBS não o reabre",
        )
    if entrada.recebida_interna is None or entrada.recebida_externa is None:
        raise _recusa(
            "SIMPLES_CAIXA_SEM_RECEBIDA",
            "regime de caixa exige recebida_interna e recebida_externa, além da receita de competência",
        )
    if mes.pa == date(2026, 12, 1) and not entrada.a_receber_integrado:
        raise _recusa(
            "SIMPLES_CAIXA_A_RECEBER",
            f"o PA 12/2026 integra à base os valores ainda não recebidos ({R140}, art. 144-C): inclua-os na receita "
            "recebida e declare a_receber_integrado",
        )
    return {
        False: dinheiro(entrada.recebida_interna, "receita interna recebida"),
        True: dinheiro(entrada.recebida_externa, "receita de exportação recebida"),
    }


def _conferir_municipio(municipio: str, uf: str | None = None) -> str:
    """UF do código IBGE do município; com `uf`, confere que é a dela."""
    try:
        achada = sigla_de(municipio[:2])
    except UfDesconhecida:
        achada = ""
    sete_digitos = len(municipio) == 7 and municipio.isascii() and municipio.isdigit()
    if not achada or not sete_digitos or uf not in (None, achada):
        raise _recusa(
            "SIMPLES_MUNICIPIO_INVALIDO",
            f"município {municipio!r} não é código IBGE de 7 dígitos"
            + (f" da UF {uf!r}" if uf else ""),
        )
    return achada


def _conferir_soma(mes: _Mes, base: dict[bool, Decimal]) -> dict[str, Decimal]:
    """A segregação fecha com a receita do mês, por mercado; devolve a receita por estabelecimento."""
    por_estabelecimento: dict[str, Decimal] = {}
    soma = {False: ZERO, True: ZERO}
    for estabelecimento in mes.entrada.estabelecimentos:
        if estabelecimento.identificador in por_estabelecimento:
            raise _recusa(
                "SIMPLES_ESTABELECIMENTO_REPETIDO",
                f"estabelecimento repetido: {estabelecimento.identificador}",
            )
        _conferir_municipio(estabelecimento.municipio, estabelecimento.uf)
        total = ZERO
        for parcela in estabelecimento.parcelas:
            receita = dinheiro(parcela.receita, f"receita de {parcela.atividade}")
            soma[parcela.exportacao] += receita
            total += receita
            if parcela.municipio_iss is not None:
                _conferir_municipio(parcela.municipio_iss)
            if parcela.uf_icms is not None and parcela.uf_icms not in siglas():
                raise _recusa(
                    "SIMPLES_UF_INVALIDA", f"uf_icms fora da tabela do IBGE: {parcela.uf_icms!r}"
                )
        por_estabelecimento[estabelecimento.identificador] = total
    for exportacao, total in soma.items():
        if total != base[exportacao]:
            raise _recusa(
                "SIMPLES_SEGREGACAO_NAO_FECHA",
                f"mercado {_mercado(exportacao)}: parcelas somam {total} e a receita do mês é {base[exportacao]}",
            )
    return por_estabelecimento


# ------------------------------------------------------------------------------------ limite e sublimite


def _conferir_limite(mes: _Mes) -> list[Acompanhamento]:
    """Limite anual por mercado. Efeito já vigente é exclusão: não há DAS a calcular."""
    linhas = []
    for exportacao in (False, True):
        situacao = mes.situacao(LIMITE_ANUAL, exportacao)
        if situacao.vigente:
            raise Excluida(
                f"excluída do Simples Nacional desde {situacao.inicio_efeito}: mercado {_mercado(exportacao)}, "
                f"{situacao.motivo} ({R140}, arts. 2º, §3º, e 3º, §2º)"
            )
        mes.limite[exportacao] = situacao
        linhas.append(_acompanhar("limite", None, exportacao, situacao))
    return linhas


def _acompanhar(teto: str, uf: str | None, exportacao: bool, situacao: Situacao) -> Acompanhamento:
    return Acompanhamento(
        teto=teto,
        uf=uf,
        mercado=_mercado(exportacao),
        valor_teto=situacao.teto,
        acumulado=situacao.acumulado,
        excesso_no_mes=situacao.excesso_no_mes,
        inicio_efeito=situacao.inicio_efeito,
        vigente=situacao.vigente,
        motivo=situacao.motivo,
        fundamento=f"{R140}, arts. 2º, §§1º a 3º, e 3º"
        if teto == "limite"
        else f"{LC123}, art. 13-A; {R140}, arts. 9º, 10 e 12",
    )


def _sublimites(mes: _Mes) -> dict[str, _SublimiteUf]:
    resultado: dict[str, _SublimiteUf] = {}
    for uf in dict.fromkeys(e.uf for e in mes.entrada.estabelecimentos):
        anual = sublimite_da_uf(uf, mes.pa.year)
        regra = _SublimiteUf(anual, {exp: mes.situacao(anual, exp) for exp in (False, True)})
        resultado[uf] = regra
        if regra.impedido and mes.inicio.year == mes.pa.year:
            mes.avisos.append(
                f"{uf}: sublimite proporcional excedido em mais de 20% no ano de início; o impedimento retroage a "
                f"{mes.inicio} e as competências anteriores precisam ser retificadas ({R140}, art. 12, §4º, I)"
            )
    return resultado


# ---------------------------------------------------------------------------------------- Fator R e anexo


def _fator_r(mes: _Mes) -> FatorR | Pendencia:
    """Fator R do mês, ou a pendência que impede o cálculo."""
    if not mes.janela:
        return fator_r_do_inicio()
    folhas = {
        quando: mes.entrada.folha_do_mes if quando == mes.pa else mes.historico[quando].folha
        for quando in mes.janela
    }
    sem_folha = [f"{quando:%Y-%m}" for quando, folha in folhas.items() if folha is None]
    if sem_folha:
        return Pendencia(
            "SIMPLES_FOLHA_AUSENTE",
            f"falta a folha de {', '.join(sem_folha)}: sem ela não há Fator R nem anexo ({R140}, art. 26)",
            "",
        )
    total = sum((folha.total() for folha in folhas.values() if folha is not None), ZERO)
    receita = sum((mes.do_mes(m, exp) for m in mes.janela for exp in (False, True)), ZERO)
    return fator_r(total, receita)


def _anexo(mes: _Mes, parcela: ParcelaReceita, fator: FatorR | None) -> str:
    atividade = parcela.atividade
    if atividade in (AtividadeSimples.INDUSTRIA, AtividadeSimples.BENS_SEM_ICMS):
        # art. 25, §1º, I, I-A e II: com CBS e IBS devidos, Anexo I, salvo IPI mantido.
        return "I" if mes.reforma and not parcela.ipi_mantido else "II"
    if atividade is AtividadeSimples.SERVICO_FATOR_R and fator is not None:
        return fator.anexo
    return {
        AtividadeSimples.REVENDA: "I",
        AtividadeSimples.IPI_E_ISS: "II",
        AtividadeSimples.SERVICO_ANEXO_IV: "IV",
    }.get(atividade, "III")


# -------------------------------------------------------------------------------- tributos de cada parcela


def _tributos_da_atividade(mes: _Mes, atividade: AtividadeSimples, anexo: str) -> list[str]:
    """Tributos que a atividade recolhe no DAS, antes de exportação, sublimite e qualificação."""
    colunas = list(mes.tabela.partilhas[anexo].colunas)
    if atividade is AtividadeSimples.IPI_E_ISS:
        return [nome for nome in colunas if nome != "ICMS"] + ["ISS"]
    if atividade is AtividadeSimples.BENS_SEM_ICMS:
        return [nome for nome in colunas if nome != "ICMS"]
    if atividade in SEM_ISS:
        colunas = [nome for nome in colunas if nome != "ISS"]
    if atividade in COM_ICMS_DO_ANEXO_I and "ICMS" in mes.tabela.partilhas["I"].colunas:
        colunas.append("ICMS")
    return colunas


def _compor(
    mes: _Mes,
    parcela: ParcelaReceita,
    anexo: str,
    trecho: Trecho,
    sublimite: _SublimiteUf,
    exigidos: Sequence[str],
) -> Percentuais:
    """Percentuais do trecho, com a troca entre ICMS e ISS de outro anexo (art. 25, §1º, VII e IX)."""
    rbt12 = mes.rbt12(parcela.exportacao)

    def do_anexo(qual: str) -> Percentuais:
        return percentuais_efetivos(
            mes.tabela,
            qual,
            # Sem janela (dois primeiros meses, com CBS e IBS devidos): 1ª faixa, qualquer receita dela dá a nominal.
            Fraction(1) if rbt12 is None else rbt12,
            trecho=trecho,
            sublimite=sublimite.anual,
            impedido=sublimite.impedido,
        )

    principal = do_anexo(anexo)
    if parcela.atividade is AtividadeSimples.IPI_E_ISS:
        outro, entra = "III", "ISS"
    elif parcela.atividade in COM_ICMS_DO_ANEXO_I:
        outro, entra = "I", "ICMS"
    else:
        return principal
    complemento = do_anexo(outro)
    # Também com o ISS fora do DAS: o excedente dele não tem destino no Anexo II.
    if entra == "ISS" and complemento.iss_excedente:
        raise _sem_fonte(
            "SIMPLES_ISS_EXCEDENTE_IPI_E_ISS",
            "ISS acima de 5% em atividade com IPI e ISS",
            "regra de redistribuição do excedente entre os tributos do Anexo II: nem a LC 123/2006 nem a Res. CGSN 140/2018, "
            "com as alterações da 190 e da 196/2026, dizem como repartir",
        )
    if entra not in exigidos:
        return principal
    principal.tributos[entra] = complemento.tributos[entra]
    return Percentuais(
        principal.faixa,
        principal.aliquota_efetiva,
        principal.tributos,
        principal.passos + complemento.passos,
        iss_excedente=principal.iss_excedente,
    )


def _conferir_qualificacao(
    mes: _Mes, parcela: ParcelaReceita, qualificacao: Qualificacao, tributos: Sequence[str]
) -> None:
    tributo, tipo, reducao = (
        qualificacao.tributo,
        qualificacao.tipo,
        qualificacao.percentual_reducao,
    )
    alcance, fundamento = QUALIFICACOES[tipo]
    if tributo not in tributos or (alcance is not None and tributo not in alcance):
        raise _recusa(
            "SIMPLES_QUALIFICACAO_INCOMPATIVEL",
            f"{tipo} não se aplica a {tributo} em {parcela.atividade} nesta competência ({fundamento})",
        )
    com_piso = tributo == "ISS" and parcela.subitem_lc116 not in SUBITENS_SEM_PISO
    if com_piso and tipo is _T.ISENCAO:
        raise _recusa(
            "SIMPLES_ISS_SEM_ISENCAO",
            "ISS não admite isenção fora dos subitens 7.02, 7.05 e 16.01 (LC 116/2003, art. 8º-A, §1º)",
        )
    if tipo not in REDUCOES:
        valida = reducao is None
    else:
        maxima = REDUCAO_MAXIMA_ISS if com_piso else Decimal("100")
        valida = reducao is not None and Decimal("0.01") <= reducao <= maxima
    if not valida:
        raise _recusa(
            "SIMPLES_REDUCAO_INVALIDA",
            f"percentual_reducao {reducao} em {tipo} de {tributo}: só nas reduções, de 0,01 a 100; ISS até 60 fora "
            "dos subitens 7.02, 7.05 e 16.01 (manual do PGDAS-D, 6.6.9)",
        )


def _fora_do_das(
    mes: _Mes, parcela: ParcelaReceita, tributos: Sequence[str], impedido: bool
) -> dict[str, str]:
    """Tributo fora do DAS nesta parcela, com o fundamento; confere as qualificações."""
    fora: dict[str, str] = {}
    if parcela.exportacao:
        saem, fundamento = _DA_EXPORTACAO[mes.reforma]
        fora.update(
            {
                nome: f"exportação ({fundamento})"
                for nome in tributos
                if nome in saem and nome not in parcela.exportacao_exceto
            }
        )
    if mes.entrada.ibs_cbs_regime_regular:
        regular = f"apurado pelo regime regular ({LC123}, art. 13, §9º)"
        fora.update({nome: regular for nome in tributos if nome in ("IBS", "CBS")})
    sobram = [nome for nome in tributos if nome not in fora]
    for qualificacao in parcela.qualificacoes:
        _conferir_qualificacao(mes, parcela, qualificacao, sobram)
        sobram.remove(qualificacao.tributo)  # uma qualificação por tributo: outra vira incompatível
        if qualificacao.tipo not in REDUCOES | {_T.EXIGIBILIDADE_SUSPENSA}:
            fundamento = QUALIFICACOES[qualificacao.tipo][1]
            fora[qualificacao.tributo] = f"{qualificacao.tipo} ({fundamento})"
    if impedido:
        direto = f"sublimite excedido: recolhido direto ao ente ({R140}, art. 12)"
        for nome in tributos:
            if nome in LOCAIS:
                fora.setdefault(nome, direto)
    return fora


def _reduzir(
    percentual: Fraction, qualificacao: Qualificacao | None, parcela: ParcelaReceita
) -> Fraction:
    """Redução do ente sobre o percentual efetivo, com o piso de 2% do ISS (manual, exemplo 12).

    Res. CGSN 140/2018, art. 31, parágrafo único: o benefício "não poderá resultar em percentual menor do que 2%". O
    piso limita a redução e nunca eleva o percentual: se a tabela já dá ISS abaixo de 2% (de 2029 em diante), a
    redução não se aplica e fica o percentual da tabela (ADR 0044).
    """
    if qualificacao is None or qualificacao.percentual_reducao is None:
        return percentual
    reduzido = percentual * (1 - Fraction(qualificacao.percentual_reducao) / 100)
    if qualificacao.tributo == "ISS" and parcela.subitem_lc116 not in SUBITENS_SEM_PISO:
        return max(reduzido, min(percentual, PISO_ISS))
    return reduzido


def _fundamento(mes: _Mes, anexo: str, qualificacao: Qualificacao | None) -> str:
    regra = f"{mes.tabela.versao_regra}, Anexo {anexo}; {R140}, art. 21, III"
    if qualificacao is None:
        return regra
    detalhe = QUALIFICACOES[qualificacao.tipo][1]
    if qualificacao.percentual_reducao is None:
        return f"{regra}; {qualificacao.tipo} ({detalhe})"
    return f"{regra}; redução de {qualificacao.percentual_reducao}% ({detalhe})"


def _conferir_atividade(mes: _Mes, parcela: ParcelaReceita) -> None:
    atividade = parcela.atividade
    if mes.pa.year >= 2033 and atividade is AtividadeSimples.IPI_E_ISS:
        raise _recusa(
            "SIMPLES_ATIVIDADE_EXTINTA",
            "a atividade com IPI e ISS simultâneos acaba em 01/01/2033 (LC 227/2026, art. 181, IV, d)",
        )
    if not mes.reforma and (
        parcela.ipi_mantido
        or parcela.contratante_publico
        or parcela.exportacao_exceto
        or atividade in ATIVIDADES_DE_2027
    ):
        raise _recusa(
            "SIMPLES_CAMPO_DE_2027",
            "ipi_mantido, contratante_publico, exportacao_exceto, bens_sem_icms e servico_sem_iss só existem de "
            f"{incidencia.INICIO_DA_INCIDENCIA:%m/%Y} em diante",
        )
    if parcela.exportacao_exceto and (
        not parcela.exportacao
        or atividade in DE_BENS
        or not set(parcela.exportacao_exceto) <= _DA_EXPORTACAO[True][0]
    ):
        raise _recusa(
            "SIMPLES_EXPORTACAO_EXCETO_INVALIDO",
            f"exportacao_exceto é de exportação de serviço e lista IPI, ICMS, ISS, IBS ou CBS ({R140}, art. 25, §4º-B)",
        )


def _apurar_parcela(
    mes: _Mes,
    estabelecimento: Estabelecimento,
    parcela: ParcelaReceita,
    sublimite: _SublimiteUf,
    fator: FatorR | None,
) -> ParcelaApurada:
    _conferir_atividade(mes, parcela)
    atividade = parcela.atividade
    anexo = _anexo(mes, parcela, fator)
    tributos = _tributos_da_atividade(mes, atividade, anexo)
    fora = _fora_do_das(mes, parcela, tributos, sublimite.impedido)
    exigidos = [nome for nome in tributos if nome not in fora]
    qualificados = {q.tributo: q for q in parcela.qualificacoes}
    passos = [f"{atividade}: Anexo {anexo} ({R140}, {FUNDAMENTO_ATIVIDADE[atividade]})"]
    if atividade is AtividadeSimples.SERVICO_FATOR_R and fator is not None:
        passos.append(
            f"Fator R = {fator.folha} / {fator.receita} = {fator.exibido()}; {fator.regra}"
        )
    trechos = [
        (trecho, razao, _compor(mes, parcela, anexo, trecho, sublimite, exigidos))
        for trecho, razao in trechos_do_mes(
            mes.receitas[parcela.exportacao],
            limite=mes.limite[parcela.exportacao],
            sublimite=sublimite.situacoes[parcela.exportacao],
            reforma=mes.reforma,
        )
    ]
    if "ISS" not in exigidos and any(percentuais.iss_excedente for _, _, percentuais in trechos):
        mes.avisos.append(
            f"{estabelecimento.identificador}, {atividade}: {AVISO_EXCEDENTE_SEM_ISS}"
        )
    passos.append("percentuais exibidos com 6 casas; cada conta usa a fração exata")
    valores = dict.fromkeys(exigidos, ZERO)
    exatos = dict.fromkeys(exigidos, Fraction(0))
    for trecho, razao, percentuais in trechos:
        receita = Fraction(parcela.receita) * razao
        passos.append(f"trecho {trecho}: receita {arredondar_centavo(receita)}")
        passos.extend(percentuais.passos)
        for nome in exigidos:
            efetivo = _reduzir(percentuais.tributos[nome], qualificados.get(nome), parcela)
            valor = arredondar_centavo(receita * efetivo / 100)
            valores[nome] += valor
            exatos[nome] += efetivo * razao
            passos.append(
                f"{nome} = {arredondar_centavo(receita)} x {texto_pct(efetivo)} = {valor}"
            )
    linhas = []
    for nome in tributos:
        if nome in fora:
            linhas.append(
                TributoDaParcela(nome, SituacaoTributo.FORA_DO_DAS, None, None, fora[nome])
            )
            continue
        qualificacao = qualificados.get(nome)
        suspensa = qualificacao is not None and qualificacao.tipo is _T.EXIGIBILIDADE_SUSPENSA
        linhas.append(
            TributoDaParcela(
                tributo=nome,
                situacao=SituacaoTributo.SUSPENSO if suspensa else SituacaoTributo.DEVIDO,
                percentual_efetivo=arredondar(exatos[nome], 6),
                valor=valores[nome],
                fundamento=_fundamento(mes, anexo, qualificacao),
                valor_exato=Fraction(parcela.receita) * exatos[nome] / 100,
            )
        )
    do_primeiro = trechos[0][2]
    aplicada = sum(exatos.values(), Fraction(0))
    total = sum(valores.values(), ZERO)
    passos.append(
        f"alíquota aplicada = soma dos percentuais efetivos de {', '.join(exigidos) or 'nenhum tributo'}"
        + (", ponderada pelos trechos" if len(trechos) > 1 else "")
        + f" = {texto_pct(aplicada)}; {parcela.receita} x {texto_pct(aplicada)} = "
        f"{decimal_da_fracao(Fraction(parcela.receita) * aplicada / 100)}; valor = soma de cada tributo arredondado "
        f"ao centavo = {total}"
    )
    return ParcelaApurada(
        estabelecimento=estabelecimento.identificador,
        uf=estabelecimento.uf,
        atividade=atividade,
        exportacao=parcela.exportacao,
        receita=parcela.receita,
        contratante_publico=parcela.contratante_publico,
        passos=tuple(passos),
        anexo=anexo,
        faixa=do_primeiro.faixa.numero,
        aliquota_efetiva=arredondar(do_primeiro.aliquota_efetiva, 6),
        aliquota_aplicada=arredondar(aplicada, 6),
        aliquota_aplicada_exata=decimal_da_fracao(aplicada),
        valor=total,
        tributos=tuple(linhas),
    )


# -------------------------------------------------------------------------------------------- valor fixo


def _valores_fixos(mes: _Mes) -> dict[str, Decimal]:
    """ICMS e ISS em valor fixo mensal (Res. CGSN 140/2018, art. 33), um por imposto no mês."""
    informados = {"ICMS": mes.entrada.valor_fixo_icms, "ISS": mes.entrada.valor_fixo_iss}
    valores = {
        nome: dinheiro(valor, f"valor fixo de {nome}")
        for nome, valor in informados.items()
        if valor is not None
    }
    com_parcela = {
        q.tributo
        for e in mes.entrada.estabelecimentos
        for p in e.parcelas
        for q in p.qualificacoes
        if q.tipo is _T.VALOR_FIXO
    }
    if set(valores) != com_parcela:
        raise _recusa(
            "SIMPLES_VALOR_FIXO_INCOMPLETO",
            f"valor fixo informado para {sorted(valores)} e parcelas qualificadas para {sorted(com_parcela)}",
        )
    if not valores:
        return {}
    if mes.inicio.year == mes.pa.year or len(mes.entrada.estabelecimentos) != 1:
        raise _recusa(
            "SIMPLES_VALOR_FIXO_VEDADO",
            f"valor fixo não cabe no ano de início nem com mais de um estabelecimento ({R140}, art. 33, §3º)",
        )
    anterior = Fraction(mes.do_ano_anterior(False) + mes.do_ano_anterior(True))
    if mes.inicio.year == mes.pa.year - 1:
        anterior = anterior * 12 / (13 - mes.inicio.month)
    no_ano = sum((valor for exp in (False, True) for _, valor in mes.do_ano(exp)[:-1]), ZERO)
    if anterior > LIMITE_VALOR_FIXO or no_ano > LIMITE_VALOR_FIXO:
        raise _recusa(
            "SIMPLES_VALOR_FIXO_VEDADO",
            f"receita acima de R$ 360.000,00 no ano anterior ou no ano ({R140}, art. 33, caput e §9º)",
        )
    baixa = anterior <= 180_000
    tetos = {
        "ICMS": Decimal("108.00") if baixa else Decimal("295.50"),
        "ISS": Decimal("162.75") if baixa else Decimal("427.50"),
    }
    for nome, valor in valores.items():
        if valor > tetos[nome]:
            raise _recusa(
                "SIMPLES_VALOR_FIXO_ACIMA_DO_TETO",
                f"valor fixo de {nome} ({valor}) acima de {tetos[nome]} ({R140}, art. 33, §2º)",
            )
    return valores


# --------------------------------------------------------------------------------------------- resultado


def _destino(
    estabelecimento: Estabelecimento, tributo: str, parcela: ParcelaReceita | None
) -> tuple[str, str, str | None] | None:
    """Ente do ICMS (UF) ou do ISS (Município) da parcela (art. 25, §9º, I); sem parcela, o do estabelecimento."""
    if tributo == "ISS":
        municipio = (parcela.municipio_iss if parcela else None) or estabelecimento.municipio
        return tributo, sigla_de(municipio[:2]), municipio
    if tributo == "ICMS":
        return tributo, (parcela.uf_icms if parcela else None) or estabelecimento.uf, None
    return None


def _receitas_acumuladas(mes: _Mes) -> tuple[ReceitaAcumulada, ...]:
    linhas = []
    for exportacao in (False, True):
        rbt12 = mes.rbt12(exportacao)
        linhas.append(
            ReceitaAcumulada(
                mercado=_mercado(exportacao),
                janela=tuple(f"{quando:%Y-%m}" for quando in mes.janela),
                rbt12=None if rbt12 is None else arredondar_centavo(rbt12),
                proporcionalizada=0 < len(mes.janela) < 12,
                rba=sum((valor for _, valor in mes.do_ano(exportacao)), ZERO),
                rbaa=mes.do_ano_anterior(exportacao),
            )
        )
    return tuple(linhas)


def _fontes(mes: _Mes) -> tuple[Fonte, ...]:
    extras: tuple[Fonte, ...] = (
        FONTES_DE_2027 if mes.pa >= incidencia.INICIO_PREVISTO_NA_LEI else ()
    )
    if mes.pa.year in FONTES_DO_SUBLIMITE:
        extras = (FONTES_DO_SUBLIMITE[mes.pa.year],)
    return mes.tabela.fontes + FONTES_DAS_REGRAS + extras


def _centavo_minimo(parcelas: list[ParcelaApurada]) -> None:
    """Tributo devido no mês que arredondou a zero vale R$ 0,01, na parcela que mais deve (art. 45-A, §2º)."""
    por_tributo: dict[str, list[tuple[int, TributoDaParcela]]] = defaultdict(list)
    for indice, parcela in enumerate(parcelas):
        for linha in parcela.tributos:
            if linha.situacao is SituacaoTributo.DEVIDO:
                por_tributo[linha.tributo].append((indice, linha))
    for linhas in por_tributo.values():
        indice, maior = max(linhas, key=lambda par: par[1].valor_exato)
        if maior.valor_exato == 0 or maior.valor:
            continue
        alvo = parcelas[indice]
        parcelas[indice] = replace(
            alvo,
            valor=(alvo.valor or ZERO) + CENTAVO,
            tributos=tuple(
                replace(linha, valor=CENTAVO) if linha is maior else linha
                for linha in alvo.tributos
            ),
            passos=(
                *alvo.passos,
                f"{maior.tributo}: menos de um centavo no mês, vale 0.01 (art. 45-A, §2º)",
            ),
        )


def apurar_avulsa(
    parcela: ParcelaReceita, *, competencia: str, rbt12: Decimal, anexo_do_fator_r: str
) -> tuple[ParcelaApurada, tuple[str, ...]]:
    """Uma parcela do mercado interno com a RBT12 pronta, pela mesma conta de `apurar`, e os avisos dela.

    É da conferência do PGDAS-D, que recebe a RBT12 e o anexo, e não o histórico. Supõe o ano dentro do sublimite e do
    limite: quem chama recusa a 6ª faixa. O anexo do Fator R vem de quem declara.
    """
    pa = competencia_de(competencia)
    receita = dinheiro(parcela.receita, "receita da parcela")
    dentro = Situacao(LIMITE_ANUAL, receita, ZERO, None, False, "dentro do teto")
    mes = _Mes(
        entrada=Apuracao(competencia, pa, receita, ZERO, ()),
        pa=pa,
        inicio=pa,
        tabela=tabela_vigente(pa),
        reforma=incidencia.ha_incidencia(pa),
        janela=(),
        receitas={False: receita, True: ZERO},
        limite={False: dentro},
        rbt12_informada=rbt12,
    )
    fator = FatorR(ZERO, ZERO, Fraction(0), anexo_do_fator_r, "anexo informado por quem declara")
    apurada = _apurar_parcela(
        mes,
        Estabelecimento("declaração", "", ""),
        parcela,
        _SublimiteUf(SUBLIMITE_OBRIGATORIO, {False: dentro}),
        fator,
    )
    return apurada, tuple(mes.avisos)


def apurar(entrada: Apuracao) -> ResultadoApuracao:
    """Calcula o mês. `SimplesInvalido` para entrada errada, `NaoSuportado` quando falta fonte."""
    mes = _abrir_mes(entrada)
    por_estabelecimento = _conferir_soma(mes, _base_de_calculo(mes))
    fixos = _valores_fixos(mes)
    limites = _conferir_limite(mes)
    sublimites = _sublimites(mes)
    for uf, regra in sublimites.items():
        for exportacao, situacao in regra.situacoes.items():
            limites.append(_acompanhar("sublimite", uf, exportacao, situacao))

    segregadas = [(e, p) for e in entrada.estabelecimentos for p in e.parcelas]
    usa_fator = any(p.atividade is AtividadeSimples.SERVICO_FATOR_R for _, p in segregadas)
    fator = _fator_r(mes) if usa_fator else None
    parcelas: list[ParcelaApurada] = []
    pendencias: list[Pendencia] = []
    devido: dict[str, Decimal] = defaultdict(lambda: ZERO)
    suspenso: dict[str, Decimal] = defaultdict(lambda: ZERO)
    destinos: dict[tuple[str, str, str | None], Decimal] = defaultdict(lambda: ZERO)

    def somar(
        onde: Estabelecimento, tributo: str, valor: Decimal, parcela: ParcelaReceita | None = None
    ) -> None:
        devido[tributo] += valor
        destino = _destino(onde, tributo, parcela)
        if destino is not None:
            destinos[destino] += valor

    for estabelecimento, parcela in segregadas:
        if isinstance(fator, Pendencia) and parcela.atividade is AtividadeSimples.SERVICO_FATOR_R:
            pendencias.append(replace(fator, estabelecimento=estabelecimento.identificador))
            parcelas.append(
                ParcelaApurada(
                    estabelecimento=estabelecimento.identificador,
                    uf=estabelecimento.uf,
                    atividade=parcela.atividade,
                    exportacao=parcela.exportacao,
                    receita=parcela.receita,
                    contratante_publico=parcela.contratante_publico,
                    passos=(fator.motivo,),
                )
            )
            continue
        resolvido = None if isinstance(fator, Pendencia) else fator
        parcelas.append(
            _apurar_parcela(
                mes, estabelecimento, parcela, sublimites[estabelecimento.uf], resolvido
            )
        )
    if mes.reforma and not pendencias:
        _centavo_minimo(parcelas)
    for (estabelecimento, parcela), apurada in zip(segregadas, parcelas, strict=True):
        for linha in apurada.tributos:
            if linha.valor is None:
                continue
            if linha.situacao is SituacaoTributo.SUSPENSO:
                suspenso[linha.tributo] += linha.valor
            else:
                somar(estabelecimento, linha.tributo, linha.valor, parcela)
    for nome, valor in fixos.items():
        somar(entrada.estabelecimentos[0], nome, valor)

    completa = not pendencias
    return ResultadoApuracao(
        competencia=f"{mes.pa:%Y-%m}",
        regime=entrada.regime,
        situacao="calculada" if completa else "pendente",
        receitas=_receitas_acumuladas(mes),
        fator_r=None if isinstance(fator, Pendencia) else fator,
        limites=tuple(limites),
        parcelas=tuple(parcelas),
        receita_por_estabelecimento=por_estabelecimento,
        total_por_tributo=tuple(
            TotalTributo(nome, devido[nome], suspenso[nome])
            for nome in dict.fromkeys([*devido, *suspenso])
            if completa
        ),
        destinos=tuple(Destino(*chave, valor) for chave, valor in destinos.items() if completa),
        valor_devido=sum(devido.values(), ZERO) if completa else None,
        valor_suspenso=sum(suspenso.values(), ZERO) if completa else None,
        pendencias=tuple(pendencias),
        avisos=(*mes.avisos, *aviso_da_transicao(mes.pa)),
        versao_regra=mes.tabela.versao_regra,
        vigencia_inicio=mes.tabela.vigora_desde,
        vigencia_fim_exclusivo=mes.tabela.fim_exclusivo,
        fontes=_fontes(mes),
    )
