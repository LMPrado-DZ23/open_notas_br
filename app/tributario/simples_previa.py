"""Prévia do Simples Nacional: valor devido do mês, partilha por tributo, vigência e memória de cálculo.

Entradas do chamador: anexo (I a V), competência (`AAAA-MM`), RBT12 e receita bruta do mês. O anexo não é
deduzido (depende da atividade, que é fato do contribuinte). Tudo o que é número de lei vem de arquivo:

- alíquota nominal e valor a deduzir: `sources/oficiais/lc123/simples-anexos-I-a-V.json`;
- percentual de repartição por tributo: `sources/oficiais/lc123/simples-partilha-anexos-I-a-V.json`;
- janela de vigência por competência: `sources/oficiais/lc123/simples-vigencia.json`.

Os três têm sha256 no `sources/manifest.yaml`, conferido por teste, e o resultado devolve o hash de cada um.

Arredondamento (a regra é nossa, não da lei, e por isso é declarada no resultado):

1. a alíquota efetiva não é arredondada antes de multiplicar: o valor devido é `receita do mês x fração
   exata` arredondado **uma vez** ao centavo, `ROUND_HALF_UP`. A alíquota com 4 casas é só exibição;
2. a partilha reparte o **valor devido já arredondado**: cada parte exata é `valor x percentual / 100`,
   truncada ao centavo (`ROUND_DOWN`); o resíduo (sempre de 0 a n-1 centavos, porque os percentuais somam
   100,00) vai, um centavo por tributo, para os de **maior fração descartada**; empate desempata pela ordem
   da coluna na tabela da lei. É o método do maior resto: a soma fecha exatamente no total, nenhuma parte
   se afasta mais de um centavo do valor exato e o resultado não depende da ordem de chamada. Arredondar
   cada parte com `ROUND_HALF_UP` deixaria a soma diferente do total; jogar o resíduo sempre no mesmo
   tributo enviesaria esse tributo.

O que é recusado com erro estável (nunca resultado silencioso nem zero no lugar de ausência): anexo
inexistente, competência fora da vigência carregada, RBT12 acima do teto, faixa com tributo sem percentual
(traço na tabela: na 6ª faixa o ICMS/ISS sai do Simples pelo sublimite), fator R, sublimite estadual,
ISS acima do teto de 5% (a tabela de redistribuição da nota (*) não foi extraída), substituição tributária e
tributação monofásica (a segregação de receitas não foi extraída).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, Decimal
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

from app.tributario.simples import (
    ARQUIVO as ARQUIVO_ANEXOS,
)
from app.tributario.simples import (
    CENTAVO,
    PERCENTUAL,
    Faixa,
    NaoSuportado,
    SemTabelaVigente,
    SimplesInvalido,
    aliquota_efetiva_fracao,
    arredondar_centavo,
    decimal_da_fracao,
    dinheiro_de,
    efetiva_exibida,
    faixa_de,
    faixas,
)

PASTA: Final = ARQUIVO_ANEXOS.parent
ARQUIVO_PARTILHA: Final = PASTA / "simples-partilha-anexos-I-a-V.json"
ARQUIVO_VIGENCIA: Final = PASTA / "simples-vigencia.json"

FORMULA: Final = (
    "aliquota efetiva = (RBT12 x aliquota nominal / 100 - valor a deduzir) / RBT12 x 100; "
    "valor devido = receita do mes x aliquota efetiva / 100"
)
REGRA_ARREDONDAMENTO: Final = (
    "valor devido: fração exata da alíquota, um único arredondamento ao centavo (ROUND_HALF_UP); "
    "partilha: cada parte truncada ao centavo (ROUND_DOWN) e o resíduo distribuído um centavo por tributo "
    "pela maior fração descartada, empate pela ordem da coluna na tabela da lei (maior resto)"
)
FONTE_FORMULA: Final = "LC 123/2006, art. 18 §1º-A"

_RE_COMPETENCIA: Final = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_RE_TETO: Final = re.compile(r"percentual efetivo máximo devido ao (\w+) será de (\d+(?:,\d+)?)%")
_MARCA_NOTA: Final = "(*)"

FONTE_FATOR_R: Final = "LC 123/2006, art. 18 §§5º-J e 5º-M (fator R): regra de escolha entre Anexo III e V não extraída"
FONTE_SUBLIMITE: Final = (
    "LC 123/2006, arts. 13-A, 19 e 20 (sublimite estadual/municipal): regra não extraída"
)
FONTE_ISS_EXCEDENTE: Final = "LC 123/2006, nota (*) dos Anexos III e IV: tabela de redistribuição do ISS excedente a 5% não extraída"
FONTE_SEGREGACAO: Final = "LC 123/2006, art. 18 §4º-A (segregação de receitas com ST ou tributação monofásica): regra não extraída"
FONTE_FAIXA_SEM_PERCENTUAL: Final = (
    "LC 123/2006, art. 13-A e arts. 19-20 (recolhimento fora do Simples do tributo sem percentual na faixa): "
    "regra não extraída"
)


class FonteCorrompida(RuntimeError):
    """O arquivo de dados contradiz uma invariante da lei (soma da partilha, nota do teto, janela vazia)."""


@dataclass(frozen=True, slots=True)
class AnexoPartilha:
    colunas: tuple[str, ...]
    faixas: dict[int, tuple[tuple[str, Decimal | None], ...]]
    tributo_com_teto: str | None = None
    teto_percentual: Decimal | None = None
    nota: str | None = None


@dataclass(frozen=True, slots=True)
class Vigencia:
    versao_regra: str
    inicio: date
    fim_exclusivo: date
    inicio_fonte: str
    fim_fonte: str


@dataclass(frozen=True, slots=True)
class Fonte:
    documento: str
    referencia: str
    arquivo: str
    sha256: str


@dataclass(frozen=True, slots=True)
class ParteTributo:
    tributo: str
    percentual: Decimal
    valor_exato: Decimal
    valor: Decimal
    ajuste_residuo: Decimal


@dataclass(frozen=True, slots=True)
class PreviaSimples:
    anexo: str
    competencia: str
    rbt12: Decimal
    receita_mes: Decimal
    faixa: Faixa
    aliquota_efetiva: Decimal
    aliquota_efetiva_exata: Decimal
    valor_devido: Decimal
    partilha: tuple[ParteTributo, ...]
    passos: tuple[str, ...]
    versao_regra: str
    vigencia_inicio: date
    vigencia_fim_exclusivo: date
    fontes: tuple[Fonte, ...]
    formula: str = FORMULA
    regra_arredondamento: str = REGRA_ARREDONDAMENTO


def _sha256(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


def _relativo(caminho: Path) -> str:
    """Rótulo do arquivo como o manifesto o registra (a pasta é fixa; o nome vem do caminho lido)."""
    return f"sources/oficiais/lc123/{caminho.name}"


def montar_partilha(bruto: dict[str, Any]) -> dict[str, AnexoPartilha]:
    """Lê a partilha e confere as invariantes da lei; dado que as contradiz é `FonteCorrompida`."""
    resultado: dict[str, AnexoPartilha] = {}
    for anexo, dados in bruto["anexos"].items():
        brutas = tuple(dados["colunas"])
        colunas = tuple(coluna.replace(_MARCA_NOTA, "").strip() for coluna in brutas)
        marcadas = [nome for nome, crua in zip(colunas, brutas, strict=True) if _MARCA_NOTA in crua]
        nota = dados.get("nota")
        tributo_com_teto: str | None = None
        teto: Decimal | None = None
        if marcadas:
            casamento = _RE_TETO.search(nota or "")
            if casamento is None or [casamento.group(1)] != marcadas:
                raise FonteCorrompida(
                    f"Anexo {anexo}: coluna {marcadas} marcada com (*) sem nota de teto que a nomeie"
                )
            tributo_com_teto = casamento.group(1)
            teto = Decimal(casamento.group(2).replace(",", "."))
        por_faixa: dict[int, tuple[tuple[str, Decimal | None], ...]] = {}
        for item in dados["faixas"]:
            percentuais = tuple(
                (
                    nome,
                    None
                    if item["percentuais"][nome] is None
                    else Decimal(item["percentuais"][nome]),
                )
                for nome in colunas
            )
            soma = sum((valor for _, valor in percentuais if valor is not None), Decimal("0"))
            if soma != PERCENTUAL:
                raise FonteCorrompida(
                    f"Anexo {anexo}, faixa {item['faixa']}: percentuais somam {soma}, não 100"
                )
            por_faixa[int(item["faixa"])] = percentuais
        resultado[anexo] = AnexoPartilha(
            colunas=colunas,
            faixas=por_faixa,
            tributo_com_teto=tributo_com_teto,
            teto_percentual=teto,
            nota=nota,
        )
    return resultado


def montar_vigencia(bruto: dict[str, Any]) -> Vigencia:
    """Janela `[inicio, fim_exclusivo)` lida do arquivo; janela vazia ou invertida é `FonteCorrompida`."""
    inicio = date.fromisoformat(bruto["inicio"])
    fim = date.fromisoformat(bruto["fim_exclusivo"])
    if fim <= inicio:
        raise FonteCorrompida(f"vigência vazia ou invertida: {inicio} a {fim}")
    return Vigencia(
        versao_regra=bruto["versao_regra"],
        inicio=inicio,
        fim_exclusivo=fim,
        inicio_fonte=bruto["inicio_fonte"]["documento"],
        fim_fonte=bruto["fim_fonte"]["documento"],
    )


@lru_cache(maxsize=1)
def partilhas() -> dict[str, AnexoPartilha]:
    return montar_partilha(json.loads(ARQUIVO_PARTILHA.read_text(encoding="utf-8")))


@lru_cache(maxsize=1)
def vigencia() -> Vigencia:
    return montar_vigencia(json.loads(ARQUIVO_VIGENCIA.read_text(encoding="utf-8")))


@lru_cache(maxsize=1)
def fontes() -> tuple[Fonte, ...]:
    """Documento, artigo/anexo e sha256 de cada arquivo usado; o hash é calculado sobre os bytes lidos."""
    anexos = json.loads(ARQUIVO_ANEXOS.read_text(encoding="utf-8"))
    janela = vigencia()
    return (
        Fonte(
            documento="LC 123/2006 (texto compilado do Planalto)",
            referencia="art. 18 §1º-A e Anexos I a V (redação da LC 155/2016)",
            arquivo="sources/oficiais/lc123/lcp123.htm",
            sha256=anexos["fonte"]["sha256"],
        ),
        Fonte(
            documento="Anexos I a V extraídos (alíquota nominal e valor a deduzir)",
            referencia="LC 123/2006, Anexos I a V, colunas 'Alíquota' e 'Valor a Deduzir (em R$)'",
            arquivo=_relativo(ARQUIVO_ANEXOS),
            sha256=_sha256(ARQUIVO_ANEXOS),
        ),
        Fonte(
            documento="Partilha extraída (percentual de repartição dos tributos)",
            referencia="LC 123/2006, Anexos I a V, tabela 'Percentual de Repartição dos Tributos'",
            arquivo=_relativo(ARQUIVO_PARTILHA),
            sha256=_sha256(ARQUIVO_PARTILHA),
        ),
        Fonte(
            documento="Janela de vigência por competência",
            referencia=f"início: {janela.inicio_fonte}; fim: {janela.fim_fonte}",
            arquivo=_relativo(ARQUIVO_VIGENCIA),
            sha256=_sha256(ARQUIVO_VIGENCIA),
        ),
    )


def competencia_de(texto: str) -> date:
    """`AAAA-MM` → primeiro dia do mês. Formato errado ou data que o calendário recusa (ano 0000) é
    `SimplesInvalido`, nunca `ValueError` cru (que a rota devolveria como 500)."""
    casamento = _RE_COMPETENCIA.match(texto)
    if casamento is None:
        raise SimplesInvalido(
            f"competência precisa ser AAAA-MM: {texto!r}", codigo="SIMPLES_COMPETENCIA_INVALIDA"
        )
    try:
        return date(int(casamento.group(1)), int(casamento.group(2)), 1)
    except ValueError as exc:
        raise SimplesInvalido(
            f"competência não é data válida: {texto!r} ({exc})",
            codigo="SIMPLES_COMPETENCIA_INVALIDA",
        ) from exc


def exigir_vigencia(competencia: date) -> Vigencia:
    janela = vigencia()
    if not janela.inicio <= competencia < janela.fim_exclusivo:
        raise SemTabelaVigente(
            f"não há tabela do Simples carregada para a competência {competencia:%Y-%m}: as tabelas valem "
            f"de {janela.inicio:%Y-%m} até antes de {janela.fim_exclusivo:%Y-%m} "
            f"({janela.inicio_fonte}; {janela.fim_fonte})",
            fonte_faltante=(
                f"tabela vigente em {competencia:%Y-%m} (a partir de {janela.fim_exclusivo:%Y-%m}: "
                "Anexos XVIII a XXII da LC 214/2025, não extraídos)"
                if competencia >= janela.fim_exclusivo
                else f"tabela anterior a {janela.inicio:%Y-%m}, não carregada"
            ),
        )
    return janela


def _recusar_combinacoes(
    *,
    fator_r: Decimal | str | None,
    sublimite_estadual: Decimal | str | None,
    substituicao_tributaria: bool,
    monofasico: bool,
) -> None:
    if fator_r is not None:
        raise NaoSuportado(
            f"não suportado: falta fonte do fator R ({FONTE_FATOR_R})",
            codigo="SIMPLES_FATOR_R_NAO_SUPORTADO",
            fonte_faltante=FONTE_FATOR_R,
        )
    if sublimite_estadual is not None:
        raise NaoSuportado(
            f"não suportado: falta fonte do sublimite estadual ({FONTE_SUBLIMITE})",
            codigo="SIMPLES_SUBLIMITE_NAO_SUPORTADO",
            fonte_faltante=FONTE_SUBLIMITE,
        )
    if substituicao_tributaria:
        raise NaoSuportado(
            f"não suportado: falta fonte da segregação com substituição tributária ({FONTE_SEGREGACAO})",
            codigo="SIMPLES_ST_NAO_SUPORTADA",
            fonte_faltante=FONTE_SEGREGACAO,
        )
    if monofasico:
        raise NaoSuportado(
            f"não suportado: falta fonte da segregação de receita monofásica ({FONTE_SEGREGACAO})",
            codigo="SIMPLES_MONOFASICO_NAO_SUPORTADO",
            fonte_faltante=FONTE_SEGREGACAO,
        )


def percentuais_da_faixa(anexo: str, faixa: int) -> tuple[tuple[str, Decimal], ...]:
    """Percentuais da faixa; traço na tabela (null) é recusa, nunca zero."""
    tabela = partilhas()[anexo]
    linha = tabela.faixas[faixa]
    ausentes = [nome for nome, valor in linha if valor is None]
    if ausentes:
        raise NaoSuportado(
            f"não suportado: Anexo {anexo}, faixa {faixa} não tem percentual para {ausentes} na tabela da "
            f"lei (traço); falta fonte do recolhimento fora do Simples ({FONTE_FAIXA_SEM_PERCENTUAL})",
            codigo="SIMPLES_FAIXA_SEM_PERCENTUAL",
            fonte_faltante=FONTE_FAIXA_SEM_PERCENTUAL,
        )
    return tuple((nome, valor) for nome, valor in linha if valor is not None)


def repartir(
    total: Decimal, percentuais: Sequence[tuple[str, Decimal]]
) -> tuple[ParteTributo, ...]:
    """Maior resto: trunca cada parte ao centavo e dá o resíduo, um centavo por vez, às maiores frações."""
    exatos = [(nome, pct, total * pct / PERCENTUAL) for nome, pct in percentuais]
    pisos = [exato.quantize(CENTAVO, rounding=ROUND_DOWN) for _, _, exato in exatos]
    centavos = int((total - sum(pisos, Decimal("0"))) / CENTAVO)
    ordem = sorted(range(len(exatos)), key=lambda i: (-(exatos[i][2] - pisos[i]), i))
    ganham = set(ordem[:centavos])
    return tuple(
        ParteTributo(
            tributo=nome,
            percentual=pct,
            valor_exato=exato,
            valor=pisos[i] + (CENTAVO if i in ganham else Decimal("0.00")),
            ajuste_residuo=CENTAVO if i in ganham else Decimal("0.00"),
        )
        for i, (nome, pct, exato) in enumerate(exatos)
    )


def _texto(valor: Decimal) -> str:
    return format(valor, "f")


def calcular_previa(
    *,
    anexo: str,
    competencia: str,
    rbt12: Decimal | str | int,
    receita_mes: Decimal | str | int,
    fator_r: Decimal | str | None = None,
    sublimite_estadual: Decimal | str | None = None,
    substituicao_tributaria: bool = False,
    monofasico: bool = False,
) -> PreviaSimples:
    """Valor devido no mês e partilha por tributo, com memória, versão da regra e fontes."""
    identificador = anexo.upper()
    faixas(identificador)  # anexo inexistente para aqui, antes de qualquer conta
    data = competencia_de(competencia)
    janela = exigir_vigencia(data)
    receita = dinheiro_de(rbt12, rotulo="RBT12")
    mensal = dinheiro_de(receita_mes, rotulo="receita do mês")
    if receita <= 0:
        raise SimplesInvalido(f"RBT12 precisa ser maior que zero (alíquota indefinida): {receita}")
    if mensal < 0:
        raise SimplesInvalido(f"receita do mês não pode ser negativa: {mensal}")
    _recusar_combinacoes(
        fator_r=fator_r,
        sublimite_estadual=sublimite_estadual,
        substituicao_tributaria=substituicao_tributaria,
        monofasico=monofasico,
    )
    faixa = faixa_de(identificador, receita)
    percentuais = percentuais_da_faixa(identificador, faixa.numero)
    fracao = aliquota_efetiva_fracao(faixa, receita)
    efetiva = decimal_da_fracao(fracao)
    tabela = partilhas()[identificador]
    if tabela.tributo_com_teto is not None and tabela.teto_percentual is not None:
        pct_teto = dict(percentuais)[tabela.tributo_com_teto]
        efetivo_tributo = fracao * Fraction(pct_teto) / 100
        if efetivo_tributo > Fraction(tabela.teto_percentual):
            raise NaoSuportado(
                f"não suportado: {tabela.tributo_com_teto} efetivo de "
                f"{_texto(decimal_da_fracao(efetivo_tributo))}% passa do "
                f"teto de {tabela.teto_percentual}% da nota (*) do Anexo {identificador}; falta fonte "
                f"({FONTE_ISS_EXCEDENTE})",
                codigo="SIMPLES_ISS_ACIMA_DO_TETO",
                fonte_faltante=FONTE_ISS_EXCEDENTE,
            )
    sem_arredondar = Fraction(mensal) * fracao / 100
    valor = arredondar_centavo(sem_arredondar)
    # A partilha reparte o valor já arredondado: `valor x percentual / 100` é exato em `Decimal` (2 + 2 casas).
    partes = repartir(valor, percentuais)
    exibida = efetiva_exibida(fracao)
    centavos_residuo = sum((parte.ajuste_residuo for parte in partes), Decimal("0.00"))

    passos = (
        f"1. competência {data:%Y-%m} dentro da vigência [{janela.inicio:%Y-%m}, "
        f"{janela.fim_exclusivo:%Y-%m}) da regra {janela.versao_regra}",
        f"2. faixa {faixa.numero} do Anexo {identificador}: RBT12 {_texto(receita)} entre "
        f"{_texto(faixa.de)} e {_texto(faixa.ate)}; alíquota nominal {_texto(faixa.aliquota_nominal)}%, "
        f"valor a deduzir {_texto(faixa.valor_a_deduzir)} (texto da lei: {' | '.join(faixa.texto_original)})",
        f"3. alíquota efetiva = ({_texto(receita)} x {_texto(faixa.aliquota_nominal)} / 100 - "
        f"{_texto(faixa.valor_a_deduzir)}) / {_texto(receita)} x 100 = {_texto(efetiva)}% "
        f"(exibida com 4 casas: {_texto(exibida)}%)",
        f"4. valor devido = {_texto(mensal)} x {_texto(efetiva)} / 100 = "
        f"{_texto(decimal_da_fracao(sem_arredondar))} (fração exata {sem_arredondar.numerator}/"
        f"{sem_arredondar.denominator}) -> {_texto(valor)} (ROUND_HALF_UP no centavo, sobre a fração)",
        *(
            f"5.{indice}. {parte.tributo} = {_texto(valor)} x {_texto(parte.percentual)} / 100 = "
            f"{_texto(parte.valor_exato)} -> {_texto(parte.valor)}"
            + (" (recebeu 0.01 do resíduo)" if parte.ajuste_residuo else "")
            for indice, parte in enumerate(partes, start=1)
        ),
        f"6. resíduo distribuído: {_texto(centavos_residuo)}; soma da partilha "
        f"{_texto(sum((parte.valor for parte in partes), Decimal('0.00')))} = valor devido {_texto(valor)}",
    )
    return PreviaSimples(
        anexo=identificador,
        competencia=f"{data:%Y-%m}",
        rbt12=receita,
        receita_mes=mensal,
        faixa=faixa,
        aliquota_efetiva=exibida,
        aliquota_efetiva_exata=efetiva,
        valor_devido=valor,
        partilha=partes,
        passos=passos,
        versao_regra=janela.versao_regra,
        vigencia_inicio=janela.inicio,
        vigencia_fim_exclusivo=janela.fim_exclusivo,
        fontes=fontes(),
    )


__all__ = [
    "FONTE_FORMULA",
    "FORMULA",
    "REGRA_ARREDONDAMENTO",
    "AnexoPartilha",
    "Fonte",
    "FonteCorrompida",
    "ParteTributo",
    "PreviaSimples",
    "Vigencia",
    "calcular_previa",
    "competencia_de",
    "exigir_vigencia",
    "fontes",
    "montar_partilha",
    "montar_vigencia",
    "partilhas",
    "percentuais_da_faixa",
    "repartir",
    "vigencia",
]
