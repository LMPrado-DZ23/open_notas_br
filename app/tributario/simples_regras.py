"""Regras do mês no Simples Nacional: janela da receita, Fator R, sublimite, excesso e percentual de cada tributo.

Funções puras, usadas pela apuração segregada (`simples_apuracao`) e pela prévia de um anexo (`simples_previa`).
Cada regra, com vigência, segmento da Resolução CGSN 140/2018 e página do manual, está no ADR 0044. As tabelas de
alíquota e partilha não moram aqui: chegam prontas em `TabelaSimples`.

Tudo é fração exata. Arredondar é de quem soma dinheiro.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import TYPE_CHECKING, Final

from app.tributario import incidencia
from app.tributario.simples import (
    DivergenciaDeFontes,
    Faixa,
    NaoSuportado,
    aliquota_efetiva_fracao,
    arredondar,
    decimal_da_fracao,
)

if TYPE_CHECKING:
    from app.tributario.simples_previa import AnexoPartilha, TabelaSimples

#: Receita bruta anual no mercado interno e, à parte, na exportação (Res. CGSN 140/2018, art. 2º, §1º).
LIMITE_ANUAL: Final = Decimal("4800000.00")
#: Sublimites de ICMS e ISS (art. 9º, caput e §1º); do ano da incidência em diante só o primeiro (LC 123/2006, art.
#: 13-A): o sublimite é do ano-calendário.
SUBLIMITE_OBRIGATORIO: Final = Decimal("3600000.00")
SUBLIMITE_FACULTATIVO: Final = Decimal("1800000.00")
#: UFs com o sublimite facultativo, por ano com fonte no repositório: Anexo XII da Res. CGSN 140/2018 (2018 a 2020) e
#: as notícias oficiais das Portarias CGSN 49/2024 (2025) e 54/2025 (2026): nenhuma nos dois.
UFS_COM_SUBLIMITE_FACULTATIVO: Final[dict[int, frozenset[str]]] = {
    2018: frozenset({"AC", "AP", "RR"}),
    2019: frozenset({"AC", "AP", "RR"}),
    2020: frozenset({"AC", "AP"}),
    2025: frozenset(),
    2026: frozenset(),
}
#: Tributos que o sublimite tira do DAS.
LOCAIS: Final = frozenset({"ICMS", "ISS", "IBS"})
CORTE_FATOR_R: Final = Fraction(28, 100)


def aviso_da_transicao(competencia: date) -> tuple[str, ...]:
    """Aviso do DAS entre o início previsto na lei e o adiado: a norma do Simples ainda não foi ajustada."""
    if not incidencia.em_transicao(competencia):
        return ()
    return (
        f"competência {competencia:%Y-%m}: DAS pelas regras vigentes em 2026 (Anexos I a V da LC 123/2006, com PIS e "
        "Cofins e sem CBS e IBS), porque a incidência da CBS e do IBS começa em "
        f"{incidencia.inicio_por_extenso()} ({incidencia.DOCUMENTO}, itens 1 e 2). As Resoluções CGSN 190 e 196/2026 "
        "ainda dizem 01/01/2027, e o ajuste anunciado no item 5 não foi publicado. Duas regras não voltam a 2026: o regime "
        "de caixa segue encerrado em 12/2026 (Res. CGSN 140/2018, art. 144-C) e o sublimite é o de "
        f"{competencia.year}, R$ 3.600.000,00 em toda UF (Res. CGSN 140/2018, art. 9º, na redação da Res. CGSN 190/2026). A janela da RBT12 e o Anexo II da indústria são leitura do item 2 "
        "do comunicado, que não cita o Simples: confira com o PGDAS-D antes de pagar",
    )


TETO_ISS: Final = Decimal("5")

#: Nota (*) dos Anexos III e IV: percentuais que recebem (alíquota efetiva - teto do ISS) na 5ª faixa, pelo ano em
#: que a tabela começa. `tests/test_simples_regras.py` confere cada número contra o texto versionado da lei.
REDISTRIBUICAO_ISS: Final[dict[tuple[str, int], dict[str, Decimal]]] = {
    chave: {tributo: Decimal(valor) for tributo, valor in linha.items()}
    for chave, linha in {
        ("III", 2018): {
            "IRPJ": "6.02",
            "CSLL": "5.26",
            "Cofins": "19.28",
            "PIS/Pasep": "4.18",
            "CPP": "65.26",
        },
        ("III", 2027): {
            "IRPJ": "6.02",
            "CSLL": "5.26",
            "CBS": "23.20",
            "CPP": "65.26",
            "IBS": "0.26",
        },
        ("III", 2029): {
            "IRPJ": "5.73",
            "CSLL": "5.01",
            "CBS": "22.33",
            "CPP": "62.13",
            "IBS": "4.80",
        },
        ("III", 2030): {
            "IRPJ": "5.46",
            "CSLL": "4.78",
            "CBS": "21.31",
            "CPP": "59.29",
            "IBS": "9.15",
        },
        ("III", 2031): {
            "IRPJ": "5.23",
            "CSLL": "4.57",
            "CBS": "20.38",
            "CPP": "56.69",
            "IBS": "13.13",
        },
        ("III", 2032): {
            "IRPJ": "5.01",
            "CSLL": "4.38",
            "CBS": "19.52",
            "CPP": "54.32",
            "IBS": "16.77",
        },
        ("IV", 2018): {"IRPJ": "31.33", "CSLL": "32.00", "Cofins": "30.13", "PIS/Pasep": "6.54"},
        ("IV", 2027): {"IRPJ": "31.33", "CSLL": "32.00", "CBS": "36.27", "IBS": "0.40"},
        ("IV", 2029): {"IRPJ": "29.38", "CSLL": "30.00", "CBS": "34.38", "IBS": "6.25"},
        ("IV", 2030): {"IRPJ": "27.65", "CSLL": "28.24", "CBS": "32.35", "IBS": "11.76"},
        ("IV", 2031): {"IRPJ": "26.11", "CSLL": "26.67", "CBS": "30.56", "IBS": "16.67"},
        ("IV", 2032): {"IRPJ": "24.74", "CSLL": "25.26", "CBS": "28.95", "IBS": "21.05"},
    }.items()
}


#: Primeira competência em que a alíquota nominal da 6ª faixa do Anexo I diverge entre a lei e a resolução (ADR 0044).
INICIO_DIVERGENCIA_ANEXO_I: Final = date(2029, 1, 1)
DIVERGENCIA_ANEXO_I: Final = (
    "divergência LC 214/2025 Anexo XVIII x Res. CGSN 196/2026, Anexo I, 6ª faixa, 2029+; aguarda correção do CGSN ou "
    "da lei. Alíquota nominal de 19,00% na LC 214/2025 (Anexo XVIII, que dá redação ao Anexo I da LC 123/2006) e de "
    "18,90% na Resolução CGSN 196/2026 (Anexo I da Res. CGSN 140/2018); resolução do CGSN não altera lei "
    "complementar e o PGDAS-D segue a resolução. O cálculo volta quando as duas trouxerem o mesmo número"
)


def recusar_divergencia(tabela: TabelaSimples, anexo: str, faixa: Faixa) -> None:
    """Anexo I, 6ª faixa, de 2029 em diante: a lei e a resolução divergem, e a célula não é calculada."""
    if anexo == "I" and faixa.numero == 6 and tabela.inicio >= INICIO_DIVERGENCIA_ANEXO_I:
        raise DivergenciaDeFontes(
            f"não suportado: Anexo I, 6ª faixa, competência de {tabela.inicio:%Y-%m} em diante: {DIVERGENCIA_ANEXO_I}",
            fonte_faltante=DIVERGENCIA_ANEXO_I,
        )


def mes_seguinte(mes: date) -> date:
    return date(mes.year + mes.month // 12, mes.month % 12 + 1, 1)


def somar_meses(mes: date, quantos: int) -> date:
    indice = mes.year * 12 + mes.month - 1 + quantos
    return date(indice // 12, indice % 12 + 1, 1)


def janela_da_receita(competencia: date, inicio: date) -> tuple[date, ...]:
    """Meses que formam a RBT12 e a FS12.

    Antes da incidência da CBS e do IBS (`app.tributario.incidencia`) são os 12 anteriores ao PA, e o mês de início usa
    a si mesmo (Res. CGSN 140/2018, art. 22, §§1º a 4º). Dela em diante são os 12 que antecedem o mês anterior ao PA, com a média do 3º ao 13º mês (arts. 21, II,
    a, e 22, §§2º e 4º, na redação da Res. CGSN 190/2026); nos dois primeiros meses vale a 1ª faixa, sem RBT12: volta
    vazia.
    """
    primeiro = inicio.replace(day=1)
    reforma = incidencia.ha_incidencia(competencia)
    if not reforma and competencia == primeiro:
        return (competencia,)
    ultimo = somar_meses(competencia, -2 if reforma else -1)
    meses = (somar_meses(ultimo, -recuo) for recuo in range(11, -1, -1))
    return tuple(mes for mes in meses if mes >= primeiro)


def anualizar(soma: Decimal, meses: int) -> Fraction:
    """Média mensal x 12; com a janela cheia é a própria soma."""
    return Fraction(soma) * 12 / meses


@dataclass(frozen=True, slots=True)
class FatorR:
    folha: Decimal
    receita: Decimal
    fator: Fraction
    anexo: str
    regra: str

    def exibido(self) -> Decimal:
        return arredondar(self.fator, 6)


def anexo_do_fator(fator: Fraction) -> str:
    return "III" if fator >= CORTE_FATOR_R else "V"


def fator_r(folha: Decimal, receita: Decimal) -> FatorR:
    """Folha / receita (interno + externo) na mesma janela, com os valores que a norma fixa quando há zero."""
    if folha == 0:
        fator, regra = Fraction(1, 100), "folha zero: fator 0,01 (art. 26, §6º, II, e §7º, I e IV)"
    elif receita == 0:
        fator, regra = (
            CORTE_FATOR_R,
            "folha sem receita: fator 0,28 (art. 26, §6º, I, e §7º, II)",
        )
    else:
        fator, regra = (
            Fraction(folha) / Fraction(receita),
            "folha / receita (art. 26, §6º, III, e §7º, III)",
        )
    return FatorR(folha, receita, fator, anexo_do_fator(fator), regra)


def fator_r_do_inicio() -> FatorR:
    """Dois primeiros meses de atividade, com a CBS e o IBS já devidos: 0,28, sem olhar a folha (art. 26, §6º)."""
    return FatorR(
        Decimal("0.00"),
        Decimal("0.00"),
        CORTE_FATOR_R,
        anexo_do_fator(CORTE_FATOR_R),
        "dois primeiros meses de atividade: fator 0,28 (art. 26, §6º, na redação da Res. CGSN 190/2026)",
    )


def sublimite_da_uf(uf: str, ano: int) -> Decimal:
    """Sublimite anual de ICMS e ISS (e IBS) da UF. Ano sem fonte no repositório é recusa."""
    if ano >= incidencia.INICIO_DA_INCIDENCIA.year:
        return SUBLIMITE_OBRIGATORIO
    adotantes = UFS_COM_SUBLIMITE_FACULTATIVO.get(ano)
    if adotantes is None:
        falta = f"Portaria CGSN com os sublimites de {ano}"
        raise NaoSuportado(
            f"não suportado: sublimite de {uf} em {ano} sem fonte ({falta})",
            codigo="SIMPLES_SUBLIMITE_SEM_FONTE",
            fonte_faltante=falta,
        )
    return SUBLIMITE_FACULTATIVO if uf in adotantes else SUBLIMITE_OBRIGATORIO


def menor_sublimite(ano: int) -> Decimal:
    """Menor sublimite que alguma UF pode ter no ano, para quem não sabe a UF. Ano sem fonte: o facultativo, que é o
    menor que a norma admite (Res. CGSN 140/2018, art. 9º, §1º)."""
    if (
        ano < incidencia.INICIO_DA_INCIDENCIA.year
        and UFS_COM_SUBLIMITE_FACULTATIVO.get(ano) != frozenset()
    ):
        return SUBLIMITE_FACULTATIVO
    return SUBLIMITE_OBRIGATORIO


@dataclass(frozen=True, slots=True)
class Situacao:
    """Receita acumulada diante de um teto anual (limite ou sublimite), num mercado."""

    teto: Decimal
    acumulado: Decimal
    #: Parte da receita do PA acima do teto (sem efeito ainda vigente).
    excesso_no_mes: Decimal
    inicio_efeito: date | None
    #: O efeito já alcança o PA.
    vigente: bool
    motivo: str


def _teto_do_ano(teto_anual: Decimal, ano: int, inicio: date) -> Decimal:
    """No ano de início, 1/12 por mês, contando o mês de início inteiro (Res. CGSN 140/2018, arts. 3º e 12, §2º)."""
    return teto_anual / 12 * (13 - inicio.month) if inicio.year == ano else teto_anual


def situacao_do_teto(
    teto_anual: Decimal,
    *,
    competencia: date,
    inicio: date,
    no_ano: Sequence[tuple[date, Decimal]],
    ano_anterior: Decimal,
) -> Situacao:
    """Compara o ano anterior e cada acumulado do ano, do primeiro mês ao PA (o último de `no_ano`)."""
    teto = _teto_do_ano(teto_anual, competencia.year, inicio)
    acumulado = sum((valor for _, valor in no_ano), Decimal("0.00"))
    teto_anterior = _teto_do_ano(teto_anual, competencia.year - 1, inicio)
    if ano_anterior > teto_anterior:
        return Situacao(
            teto=teto,
            acumulado=acumulado,
            excesso_no_mes=Decimal("0.00"),
            inicio_efeito=date(competencia.year, 1, 1),
            vigente=True,
            motivo=f"receita de {competencia.year - 1} ({ano_anterior}) acima de {teto_anterior}",
        )
    ate_agora = Decimal("0.00")
    for mes, valor in no_ano:
        ate_agora += valor
        if ate_agora > teto * 12 / 10:
            retroage = inicio.year == competencia.year
            efeito = inicio if retroage else mes_seguinte(mes)
            return Situacao(
                teto=teto,
                acumulado=acumulado,
                excesso_no_mes=min(no_ano[-1][1], acumulado - teto),
                inicio_efeito=efeito,
                vigente=efeito <= competencia or retroage,
                motivo=f"acumulado até {mes:%Y-%m} ({ate_agora}) mais de 20% acima de {teto}",
            )
    if acumulado > teto:
        return Situacao(
            teto=teto,
            acumulado=acumulado,
            excesso_no_mes=min(no_ano[-1][1], acumulado - teto),
            inicio_efeito=date(competencia.year + 1, 1, 1),
            vigente=False,
            motivo=f"acumulado do ano ({acumulado}) até 20% acima de {teto}",
        )
    return Situacao(teto, acumulado, Decimal("0.00"), None, False, "dentro do teto")


class Trecho(StrEnum):
    """Parte da receita do mês, pela posição do acumulado do ano (Res. CGSN 140/2018, art. 24)."""

    NORMAL = "normal"
    ACIMA_DO_SUBLIMITE = "acima_do_sublimite"
    ACIMA_DO_LIMITE = "acima_do_limite"


def trechos_do_mes(
    receita_mes: Decimal, *, limite: Situacao, sublimite: Situacao, reforma: bool
) -> tuple[tuple[Trecho, Fraction], ...]:
    """Razão de cada trecho na receita do mês (art. 24, §§2º a 7º); a soma é 1.

    Com a CBS e o IBS devidos o excesso é tributado junto com o resto (LC 123/2006, art. 18, §§16 a 17-C): um trecho só.
    """
    if reforma or receita_mes == 0:
        return ((Trecho.NORMAL, Fraction(1)),)
    acima_limite = Fraction(limite.excesso_no_mes) / Fraction(receita_mes)
    acima_sublimite = (
        acima_limite
        if sublimite.vigente
        else Fraction(sublimite.excesso_no_mes) / Fraction(receita_mes)
    )
    partes = (
        (Trecho.NORMAL, 1 - acima_sublimite),
        (Trecho.ACIMA_DO_SUBLIMITE, acima_sublimite - acima_limite),
        (Trecho.ACIMA_DO_LIMITE, acima_limite),
    )
    return tuple((trecho, razao) for trecho, razao in partes if razao > 0)


@dataclass(frozen=True, slots=True)
class Percentuais:
    """Percentual efetivo de cada tributo sobre a receita (soma não precisa dar a alíquota efetiva do anexo)."""

    faixa: Faixa
    aliquota_efetiva: Fraction
    tributos: dict[str, Fraction]
    passos: tuple[str, ...]
    #: O ISS passou do teto e a diferença foi para os outros tributos do anexo.
    iss_excedente: bool = False


#: ISS acima do teto numa receita cujo ISS não vai no DAS (ADR 0044, decisão 3). Nenhuma fonte versionada mostra o caso.
AVISO_EXCEDENTE_SEM_ISS: Final = (
    "ISS acima do teto numa receita em que o ISS não é pago no DAS: o excedente ficou nos demais tributos, pela leitura "
    "literal da Res. CGSN 140/2018 (art. 21, III, transfere a diferença; o art. 25 desconsidera só o percentual do "
    "ISS). Nem a resolução nem o manual do PGDAS-D trazem exemplo desse caso: confira com o PGDAS-D antes de pagar"
)


def texto_pct(valor: Fraction) -> str:
    return f"{decimal_da_fracao(valor):.6f}%"


def redistribuicao_do_iss(anexo: str, inicio: date, partilha: AnexoPartilha) -> dict[str, Fraction]:
    """Fração do excedente do ISS que cada tributo recebe; soma 1.

    Tabela da nota (*) quando a lei a traz; a diferença centesimal vai ao maior percentual (LC 123/2006, art. 18,
    §1º-B, II). Sem nota (Anexo V), proporção exata dos federais da 5ª faixa e, quando devido, também do IBS
    (art. 21, III, na redação da Res. CGSN 196/2026).
    """
    tabela = REDISTRIBUICAO_ISS.get((anexo, inicio.year))
    if tabela is None:
        recebem = {
            nome: Fraction(valor)
            for nome, valor in partilha.faixas[5]
            if valor is not None and nome not in ("ICMS", "ISS")
        }
        total = sum(recebem.values(), Fraction(0))
        return {nome: valor / total for nome, valor in recebem.items()}
    fracoes = {nome: Fraction(valor) / 100 for nome, valor in tabela.items()}
    maior = max(tabela, key=lambda nome: tabela[nome])
    fracoes[maior] += 1 - sum(fracoes.values(), Fraction(0))
    return fracoes


def percentuais_efetivos(
    tabela: TabelaSimples,
    anexo: str,
    rbt12: Fraction,
    *,
    trecho: Trecho = Trecho.NORMAL,
    sublimite: Decimal = SUBLIMITE_OBRIGATORIO,
    impedido: bool = False,
) -> Percentuais:
    """Percentual efetivo de cada tributo do anexo (Res. CGSN 140/2018, arts. 21, 22, §5º, e 24).

    `rbt12` zero vale R$ 1,00 (art. 21, parágrafo único). `impedido`: ICMS, ISS e IBS fora do DAS pelo sublimite.
    RBT12 acima do teto do anexo usa a última faixa com a receita real. Na 6ª faixa, sem impedimento, ICMS, ISS e
    (quando devido) IBS saem da 5ª faixa: art. 21, III, b, até 2026 e art. 21, IV, depois.
    """
    faixas = tabela.faixas[anexo]
    partilha = tabela.partilhas[anexo]
    base = rbt12 or Fraction(1)
    faixa = next((f for f in faixas if base <= f.ate), faixas[-1])
    # Acima do limite (6ª faixa no teto) só existe antes da incidência da CBS e do IBS: depois o excesso é um trecho só.
    recusar_divergencia(tabela, anexo, faixa)
    efetiva = aliquota_efetiva_fracao(faixa, base)
    passos = [
        f"Anexo {anexo}, faixa {faixa.numero}: (RBT12 x {faixa.aliquota_nominal}% - {faixa.valor_a_deduzir}) / "
        f"RBT12 = {texto_pct(efetiva)}"
    ]
    if trecho is Trecho.ACIMA_DO_LIMITE:
        # art. 24, II, a: federais na 6ª faixa, com a receita no teto dela.
        dos_federais, taxa = faixas[-1], aliquota_efetiva_fracao(faixas[-1], faixas[-1].ate)
        passos.append(f"acima do limite: federais pela 6ª faixa no teto, {texto_pct(taxa)}")
    else:
        dos_federais, taxa = faixa, efetiva
    tributos = {
        nome: taxa * Fraction(pct) / 100
        for nome, pct in partilha.faixas[dos_federais.numero]
        if pct is not None and nome not in LOCAIS
    }
    locais = [nome for nome in partilha.colunas if nome in LOCAIS]
    ultima = faixa is faixas[-1]
    if impedido and (ultima or trecho is Trecho.ACIMA_DO_LIMITE):
        return Percentuais(faixa, efetiva, tributos, tuple(passos))
    if trecho is Trecho.NORMAL:
        referencia, receita = (faixas[4] if ultima else faixa), base
    else:
        # art. 24, I, b: 4ª faixa no sublimite de 1,8 milhão, 5ª no de 3,6 milhões, com a receita no teto dela.
        referencia = faixas[3] if sublimite == SUBLIMITE_FACULTATIVO else faixas[4]
        receita = Fraction(referencia.ate)
    taxa_local = aliquota_efetiva_fracao(referencia, receita)
    da_referencia = dict(partilha.faixas[referencia.numero])
    for nome in locais:
        tributos[nome] = taxa_local * Fraction(da_referencia[nome] or 0) / 100
    if referencia is not faixa or trecho is not Trecho.NORMAL:
        passos.append(
            f"{' e '.join(locais)} pela {referencia.numero}ª faixa com receita "
            f"{decimal_da_fracao(receita):.2f}: {texto_pct(taxa_local)} x percentual de repartição"
        )
    teto = Fraction(partilha.teto_percentual or TETO_ISS)
    excedente = tributos.get("ISS", Fraction(0)) - teto
    if excedente > 0:
        fracoes = redistribuicao_do_iss(anexo, tabela.inicio, partilha)
        tributos["ISS"] = teto
        if referencia is faixa and trecho is Trecho.NORMAL:
            # nota (*): (alíquota efetiva - teto) x percentual substitui a repartição da 5ª faixa.
            tributos.update({nome: (efetiva - teto) * f for nome, f in fracoes.items()})
        else:
            for nome, f in fracoes.items():
                tributos[nome] += excedente * f
        passos.append(
            f"ISS limitado a {decimal_da_fracao(teto)}%; excedente de {texto_pct(excedente)} nos demais tributos "
            "(nota (*) do anexo)"
        )
    if impedido:
        tributos = {nome: valor for nome, valor in tributos.items() if nome not in LOCAIS}
    return Percentuais(faixa, efetiva, tributos, tuple(passos), excedente > 0)
