"""Prévia do Simples Nacional: valor devido do mês, partilha por tributo, vigência e memória de cálculo.

Entradas do chamador: anexo (I a V), competência (`AAAA-MM`), RBT12 e receita bruta do mês. O anexo não é
deduzido (depende da atividade, que é fato do contribuinte). Tudo o que é número de lei vem de arquivo:

- alíquota nominal e valor a deduzir: `sources/oficiais/lc123/simples-anexos-I-a-V.json`;
- percentual de repartição por tributo: `sources/oficiais/lc123/simples-partilha-anexos-I-a-V.json`;
- janela de vigência por competência: `sources/oficiais/lc123/simples-vigencia.json`.

Os três têm sha256 no `sources/manifest.yaml`, conferido por teste, e o resultado devolve o hash de cada um.

De 2027 em diante (LC 214/2025, art. 519 c/c art. 544, III) os Anexos I a V passam a ter a redação dos Anexos
XVIII a XXII da LC 214, com CBS e IBS na partilha: alíquota, valor a deduzir e partilha por vigência (2027-2028,
2029, 2030, 2031, 2032 e 2033 em diante) vêm de
`sources/oficiais/motor-tributario-3-2026-12-14/simples-anexos-XVIII-a-XXII.json`, extraído do texto compilado
por `scripts/extrair_simples_lc214.py` (o teste refaz a extração e compara). A conta e a partilha são as mesmas.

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

Na vigência da LC 123 (até 2026) a prévia aplica ainda a Resolução CGSN 140/2018, art. 21, III:

- **teto do ISS** (alínea "a"; nota (*) dos Anexos III e IV da LC 123): o percentual efetivo do ISS é no máximo 5%
  e o excesso passa aos tributos federais da mesma faixa, na proporção dos seus percentuais. Na 5ª faixa dos Anexos
  III e IV a lei publica essa proporção já calculada, `(Alíquota efetiva - 5%) x N%`, e é ela que vale: os N% são
  lidos do HTML da lei (`tabelas_do_teto_do_iss`). Nas outras faixas a proporção é a dos percentuais federais;
- **6ª faixa** (alínea "b"): o traço da tabela não é zero nem recusa. Se o sublimite de R$ 3.600.000,00 (art. 9º,
  §1º) não foi excedido, os federais seguem a 6ª faixa e o ICMS ou o ISS tem percentual efetivo
  `[(RBT12 x alíquota nominal da 5ª faixa - parcela a deduzir da 5ª faixa) / RBT12] x percentual do ICMS/ISS da
  5ª faixa`, também sujeito ao teto do ISS. Quem diz se o sublimite foi excedido é o chamador
  (`sublimite_excedido`): depende da receita acumulada no ano-calendário (art. 12), que a prévia não recebe.

O que é recusado com erro estável (nunca resultado silencioso nem zero no lugar de ausência): anexo
inexistente, competência fora da vigência carregada, RBT12 acima do teto, 6ª faixa sem dizer se o sublimite foi
excedido, sublimite excedido (art. 24 da Resolução CGSN 140: proporção da receita excedente, não implementada),
6ª faixa e teto do ISS de 2027 em diante (a LC 214/2025 põe o IBS na partilha e muda o teto ano a ano; a regra
da Resolução CGSN para essas tabelas não está no repositório), fator R, sublimite estadual, substituição
tributária e tributação monofásica (a segregação de receitas não foi extraída).
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

from app.tributario.regimes import LC214
from app.tributario.simples import (
    ANEXOS,
    CENTAVO,
    PERCENTUAL,
    RAIZ,
    Faixa,
    NaoSuportado,
    SemTabelaVigente,
    SimplesInvalido,
    aliquota_efetiva_fracao,
    arredondar,
    arredondar_centavo,
    decimal_da_fracao,
    dinheiro_de,
    efetiva_exibida,
    faixa_de,
    faixas,
    montar_faixas,
)
from app.tributario.simples import (
    ARQUIVO as ARQUIVO_ANEXOS,
)

PASTA: Final = ARQUIVO_ANEXOS.parent
ARQUIVO_PARTILHA: Final = PASTA / "simples-partilha-anexos-I-a-V.json"
ARQUIVO_VIGENCIA: Final = PASTA / "simples-vigencia.json"
#: Anexos XVIII a XXII da LC 214/2025 (redação dos Anexos I a V da LC 123 de 2027 em diante), extraídos por
#: `scripts/extrair_simples_lc214.py`; o teste confere a extração contra o HTML versionado.
ARQUIVO_LC214_ROTULO: Final = (
    "sources/oficiais/motor-tributario-3-2026-12-14/simples-anexos-XVIII-a-XXII.json"
)
ARQUIVO_LC214: Final = RAIZ / ARQUIVO_LC214_ROTULO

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

_RE_COMPETENCIA: Final = re.compile(r"^([0-9]{4})-(0[1-9]|1[0-2])$")
_RE_TETO: Final = re.compile(
    r"percentual efetivo máximo devido ao (\w+) será de ([0-9]+(?:,[0-9]+)?)%"
)
_MARCA_NOTA: Final = "(*)"

FONTE_FATOR_R: Final = "LC 123/2006, art. 18 §§5º-J e 5º-M (fator R): regra de escolha entre Anexo III e V não extraída"
FONTE_SUBLIMITE: Final = (
    "LC 123/2006, arts. 13-A, 19 e 20 (sublimite estadual/municipal): regra não extraída"
)
FONTE_ISS_EXCEDENTE: Final = (
    "LC 214/2025, nota (*) dos Anexos XX e XXI (redação da LC 227/2026): tabela de redistribuição do ISS excedente "
    "ao teto do ano (com o IBS entre os destinatários) não extraída"
)
FONTE_SEGREGACAO: Final = "LC 123/2006, art. 18 §4º-A (segregação de receitas com ST ou tributação monofásica): regra não extraída"
FONTE_FAIXA_SEM_PERCENTUAL: Final = (
    "LC 123/2006, art. 13-A e Resolução CGSN 140/2018, art. 21, III, b, valem para os Anexos I a V da LC 123; "
    "para os Anexos XVIII a XXII da LC 214/2025 (ICMS e IBS sem percentual na 6ª faixa) a regra não está no "
    "repositório"
)
FONTE_TETO_ISS: Final = (
    "Resolução CGSN 140/2018, art. 21, III, a; LC 123/2006, nota (*) dos Anexos III e IV"
)
FONTE_SEXTA_FAIXA: Final = "Resolução CGSN 140/2018, art. 21, III, b; LC 123/2006, art. 13-A"
FONTE_SUBLIMITE_EXCEDIDO: Final = (
    "Resolução CGSN 140/2018, art. 24 (parcela da receita que excede o sublimite): está no repositório, mas o "
    "cálculo pede a receita acumulada no ano por estabelecimento e não foi implementado"
)
#: Teto do percentual efetivo do ISS (Resolução CGSN 140/2018, art. 21, III, a: "5% (cinco por cento)").
TETO_ISS: Final = Decimal("5")
_TRIBUTOS_LOCAIS: Final = frozenset({"ICMS", "ISS"})
ARQUIVO_LEI: Final = PASTA / "lcp123.htm"
_RE_NOTA_TABELA: Final = re.compile(
    r"Sendo assim, na 5 ?a faixa, quando a alíquota efetiva for superior a (?P<limiar>[0-9]+(?:,[0-9]+)?)%, a "
    r"repartição será: (?P<cabecalho>.*?) 5 ?a Faixa, ?com ?alíquota efetiva superior a (?P=limiar)%"
    r"(?P<corpo>.*?)Percentual de ISS fixo em (?P<fixo>[0-9]+(?:,[0-9]+)?)%"
)
#: O travessão é o do texto da lei, não um hífen.
_RE_PARCELA: Final = re.compile(r"\(?Alíquota efetiva – ([0-9]+(?:,[0-9]+)?)%\) x ([0-9]+,[0-9]+)%")  # noqa: RUF001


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
class TabelaSimples:
    """Alíquotas e partilha dos cinco anexos numa vigência, com a origem de cada número."""

    versao_regra: str
    inicio: date
    #: `None`: a tabela vale sem data de fim (Anexos XVIII a XXII, de 2033 em diante).
    fim_exclusivo: date | None
    inicio_fonte: str
    fim_fonte: str
    faixas: dict[str, tuple[Faixa, ...]]
    partilhas: dict[str, AnexoPartilha]
    fontes: tuple[Fonte, ...]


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
    vigencia_fim_exclusivo: date | None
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


@dataclass(frozen=True, slots=True)
class TabelaTetoIss:
    """A repartição da nota (*) de um anexo na 5ª faixa: `(Alíquota efetiva - teto) x percentual` por federal."""

    limiar: Decimal
    teto: Decimal
    federais: tuple[tuple[str, Decimal], ...]


def _texto_da_lei(bruto: bytes) -> str:
    """HTML do Planalto (cp1252) achatado: sem tags, entidades resolvidas e espaços colapsados."""
    texto = re.sub(r"<[^>]+>", " ", bruto.decode("cp1252"))
    return re.sub(r"\s+", " ", html.unescape(texto))


def _br(valor: str) -> Decimal:
    return Decimal(valor.replace(",", "."))


def montar_tabelas_do_teto(
    texto: str, partilha: dict[str, AnexoPartilha]
) -> dict[str, TabelaTetoIss]:
    """Lê do texto da lei a repartição da nota (*) de cada anexo com teto; o que não fecha é `FonteCorrompida`.

    A nota de cada anexo é achada pelo limiar que a partilha já registrou ("superior a 14,92537%"). Confere: uma
    tabela por limiar, cabeçalho igual às colunas da partilha, um percentual por tributo federal, o teto da
    fórmula igual ao da nota e ao fixo do ISS, e soma 100,00.
    """
    achadas: dict[str, list[re.Match[str]]] = {}
    for casamento in _RE_NOTA_TABELA.finditer(texto):
        achadas.setdefault(casamento.group("limiar"), []).append(casamento)
    resultado: dict[str, TabelaTetoIss] = {}
    for anexo, tabela in partilha.items():
        if tabela.tributo_com_teto is None or tabela.teto_percentual is None:
            continue
        limiar = re.search(r"superior a ([0-9]+(?:,[0-9]+)?)%", tabela.nota or "")
        if limiar is None:
            raise FonteCorrompida(
                f"Anexo {anexo}: a nota (*) não diz a partir de que alíquota vale a tabela"
            )
        casamentos = achadas.get(limiar.group(1), [])
        if len(casamentos) != 1:
            raise FonteCorrompida(
                f"Anexo {anexo}: esperada uma tabela da nota (*), achei {len(casamentos)}"
            )
        casamento = casamentos[0]
        cabecalho = casamento.group("cabecalho").removeprefix("Faixa ").split(" ")
        federais = [nome for nome in tabela.colunas if nome != tabela.tributo_com_teto]
        parcelas = _RE_PARCELA.findall(casamento.group("corpo"))
        tetos = {_br(teto) for teto, _ in parcelas} | {_br(casamento.group("fixo"))}
        percentuais = tuple(_br(pct) for _, pct in parcelas)
        if (
            cabecalho != list(tabela.colunas)
            or len(percentuais) != len(federais)
            or tetos != {tabela.teto_percentual}
            or sum(percentuais, Decimal("0")) != PERCENTUAL
        ):
            raise FonteCorrompida(
                f"Anexo {anexo}: a tabela da nota (*) não fecha com a partilha ({cabecalho}, {parcelas})"
            )
        resultado[anexo] = TabelaTetoIss(
            limiar=_br(limiar.group(1)),
            teto=tabela.teto_percentual,
            federais=tuple(zip(federais, percentuais, strict=True)),
        )
    return resultado


@lru_cache(maxsize=1)
def tabelas_do_teto_do_iss() -> dict[str, TabelaTetoIss]:
    """Tabelas da nota (*) dos Anexos III e IV, lidas do HTML cujo hash os JSON da LC 123 declaram."""
    bruto = ARQUIVO_LEI.read_bytes()
    esperado = json.loads(ARQUIVO_ANEXOS.read_text(encoding="utf-8"))["fonte"]["sha256"]
    if hashlib.sha256(bruto).hexdigest() != esperado:
        raise FonteCorrompida(f"{ARQUIVO_LEI.name} não é o HTML de onde os anexos foram extraídos")
    return montar_tabelas_do_teto(_texto_da_lei(bruto), partilhas())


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
    """Janela da LC 123 (até 2026); antes dela não há tabela carregada."""
    janela = vigencia()
    if competencia < janela.inicio:
        raise SemTabelaVigente(
            f"não há tabela do Simples carregada para a competência {competencia:%Y-%m}: a primeira tabela "
            f"vale de {janela.inicio:%Y-%m} ({janela.inicio_fonte})",
            fonte_faltante=f"tabela anterior a {janela.inicio:%Y-%m}, não carregada",
        )
    return janela


def _tabela_lc123(janela: Vigencia) -> TabelaSimples:
    return TabelaSimples(
        versao_regra=janela.versao_regra,
        inicio=janela.inicio,
        fim_exclusivo=janela.fim_exclusivo,
        inicio_fonte=janela.inicio_fonte,
        fim_fonte=janela.fim_fonte,
        faixas={anexo: faixas(anexo) for anexo in ANEXOS},
        partilhas=partilhas(),
        fontes=fontes(),
    )


def _data(texto: str | None) -> date | None:
    return None if texto is None else date.fromisoformat(texto)


def montar_tabelas_lc214(bruto: dict[str, Any]) -> tuple[TabelaSimples, ...]:
    """Uma tabela por vigência da partilha, com as alíquotas da vigência que a contém (Anexos XVIII a XXII).

    Vigência que não casa entre os anexos, buraco entre vigências ou partilha sem alíquota é `FonteCorrompida`.
    """
    anexos: dict[str, Any] = bruto["anexos"]
    janelas = [(p["inicio"], p["fim_exclusivo"]) for p in anexos["I"]["partilhas"]]
    tabelas: list[TabelaSimples] = []
    anterior: date | None = None
    for inicio_texto, fim_texto in janelas:
        inicio, fim = date.fromisoformat(inicio_texto), _data(fim_texto)
        if anterior is not None and inicio != anterior:
            raise FonteCorrompida(f"Anexos XVIII a XXII: vigência {inicio} não continua {anterior}")
        anterior = fim
        por_faixa: dict[str, tuple[Faixa, ...]] = {}
        por_partilha: dict[str, Any] = {}
        for anexo, dados in anexos.items():
            partilha = next(
                (
                    p
                    for p in dados["partilhas"]
                    if (p["inicio"], p["fim_exclusivo"]) == (inicio_texto, fim_texto)
                ),
                None,
            )
            aliquota = next(
                (
                    a
                    for a in dados["aliquotas"]
                    if date.fromisoformat(a["inicio"]) <= inicio
                    and (
                        a["fim_exclusivo"] is None
                        or inicio < date.fromisoformat(a["fim_exclusivo"])
                    )
                ),
                None,
            )
            if partilha is None or aliquota is None:
                raise FonteCorrompida(
                    f"Anexo {dados['anexo_lc214']} sem partilha ou alíquota para a vigência {inicio}"
                )
            por_faixa[anexo] = montar_faixas(aliquota["faixas"])
            por_partilha[anexo] = partilha
        if fim is None:
            referencia, sufixo = f"vigência de {inicio:%Y} em diante", "-EM-DIANTE"
        elif fim.year - 1 == inicio.year:
            referencia, sufixo = f"vigência em {inicio:%Y}", ""
        else:
            referencia, sufixo = f"vigência de {inicio:%Y} a {fim.year - 1}", f"-{fim.year - 1}"
        tabelas.append(
            TabelaSimples(
                versao_regra=f"LC214-ANEXOS-XVIII-XXII-{inicio:%Y}{sufixo}",
                inicio=inicio,
                fim_exclusivo=fim,
                inicio_fonte=f"LC 214/2025, art. 519 c/c art. 544, III, e Anexos XVIII a XXII ({referencia})",
                fim_fonte=(
                    "sem fim: última tabela dos Anexos XVIII a XXII"
                    if fim is None
                    else f"LC 214/2025, Anexos XVIII a XXII: tabela seguinte a partir de {fim:%Y}"
                ),
                faixas=por_faixa,
                partilhas=montar_partilha({"anexos": por_partilha}),
                fontes=_fontes_lc214(referencia),
            )
        )
    return tuple(tabelas)


def _fontes_lc214(referencia: str) -> tuple[Fonte, ...]:
    return (
        Fonte(
            documento=LC214.documento,
            referencia=f"art. 18 §1º-A da LC 123/2006; art. 519 e Anexos XVIII a XXII da LC 214/2025 (redação dos "
            f"Anexos I a V da LC 123 a partir de 2027, art. 544, III), {referencia}",
            arquivo=LC214.arquivo,
            sha256=LC214.sha256,
        ),
        Fonte(
            documento="Alíquotas e partilha extraídas da LC 214/2025 (scripts/extrair_simples_lc214.py)",
            referencia="Anexos XVIII a XXII: 'Alíquota', 'Valor a Deduzir (em R$)' e 'Percentual de Repartição dos "
            "Tributos', texto vigente (o riscado é descartado)",
            arquivo=ARQUIVO_LC214_ROTULO,
            sha256=_sha256(ARQUIVO_LC214),
        ),
    )


@lru_cache(maxsize=1)
def tabelas_lc214() -> tuple[TabelaSimples, ...]:
    return montar_tabelas_lc214(json.loads(ARQUIVO_LC214.read_text(encoding="utf-8")))


def tabela_vigente(competencia: date) -> TabelaSimples:
    """Tabela da competência: LC 123 (Anexos I a V) até 2026; LC 214 (Anexos XVIII a XXII) de 2027 em diante."""
    janela = exigir_vigencia(competencia)
    if competencia < janela.fim_exclusivo:
        return _tabela_lc123(janela)
    for tabela in tabelas_lc214():
        if tabela.inicio <= competencia and (
            tabela.fim_exclusivo is None or competencia < tabela.fim_exclusivo
        ):
            return tabela
    tabelas = tabelas_lc214()
    inicio = f"começa em {tabelas[0].inicio:%Y-%m}" if tabelas else "não foi carregada"
    raise SemTabelaVigente(
        f"não há tabela do Simples carregada para a competência {competencia:%Y-%m}: a da LC 123 vale até antes "
        f"de {janela.fim_exclusivo:%Y-%m} e a da LC 214/2025 {inicio}",
        fonte_faltante=f"tabela vigente em {competencia:%Y-%m}, entre as duas carregadas",
    )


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


def _maior_resto(
    total: Decimal, partes: Sequence[tuple[str, Decimal, Fraction, Decimal]]
) -> tuple[ParteTributo, ...]:
    """Maior resto sobre `(tributo, percentual exibido, valor exato, valor exato para exibir)`.

    Trunca cada parte ao centavo e dá o resíduo, um centavo por vez, às maiores frações descartadas; empate vai
    à coluna anterior da tabela da lei.
    """
    pisos = [
        Decimal(math.floor(exato * 100)).scaleb(-2).quantize(CENTAVO) for _, _, exato, _ in partes
    ]
    centavos = int((total - sum(pisos, Decimal("0"))) / CENTAVO)
    ordem = sorted(range(len(partes)), key=lambda i: (-(partes[i][2] - Fraction(pisos[i])), i))
    ganham = set(ordem[:centavos])
    return tuple(
        ParteTributo(
            tributo=nome,
            percentual=percentual,
            valor_exato=exibido,
            valor=pisos[i] + (CENTAVO if i in ganham else Decimal("0.00")),
            ajuste_residuo=CENTAVO if i in ganham else Decimal("0.00"),
        )
        for i, (nome, percentual, _, exibido) in enumerate(partes)
    )


def repartir(
    total: Decimal, percentuais: Sequence[tuple[str, Decimal]]
) -> tuple[ParteTributo, ...]:
    """Partilha pela tabela da faixa: cada parte exata é `total x percentual / 100`."""
    return _maior_resto(
        total,
        [
            (nome, pct, Fraction(total) * Fraction(pct) / 100, total * pct / PERCENTUAL)
            for nome, pct in percentuais
        ],
    )


def repartir_efetivos(
    total: Decimal, efetivos: Sequence[tuple[str, Fraction]]
) -> tuple[ParteTributo, ...]:
    """Partilha pelos percentuais efetivos de cada tributo (Resolução CGSN 140/2018, art. 21, III).

    Usada quando a partilha da tabela foi alterada (teto do ISS, 6ª faixa): a parte de cada tributo no valor devido
    é o seu percentual efetivo sobre a soma deles. O percentual devolvido é essa participação, com 4 casas.
    """
    soma = sum((efetivo for _, efetivo in efetivos), Fraction(0))
    partes = []
    for nome, efetivo in efetivos:
        exato = Fraction(total) * efetivo / soma
        partes.append((nome, arredondar(efetivo / soma * 100, 4), exato, decimal_da_fracao(exato)))
    return _maior_resto(total, partes)


def _texto(valor: Decimal) -> str:
    return format(valor, "f")


def _pct(valor: Fraction) -> str:
    return _texto(decimal_da_fracao(valor))


def _recusar_sem_percentual(anexo: str, faixa: int, ausentes: Sequence[str]) -> NaoSuportado:
    return NaoSuportado(
        f"não suportado: Anexo {anexo}, faixa {faixa} não tem percentual para {list(ausentes)} na tabela da "
        f"lei (traço); falta fonte do recolhimento fora do Simples ({FONTE_FAIXA_SEM_PERCENTUAL})",
        codigo="SIMPLES_FAIXA_SEM_PERCENTUAL",
        fonte_faltante=FONTE_FAIXA_SEM_PERCENTUAL,
    )


def _sexta_faixa(
    anexo: str,
    janela: TabelaSimples,
    receita: Decimal,
    fracao: Fraction,
    sublimite_excedido: bool | None,
    passos: list[str],
) -> list[tuple[str, Fraction]]:
    """Percentuais efetivos na 6ª faixa da LC 123 (Resolução CGSN 140/2018, art. 21, III, b)."""
    linha = janela.partilhas[anexo].faixas[6]
    locais = [nome for nome, valor in linha if valor is None]
    if sublimite_excedido is None:
        raise SimplesInvalido(
            f"Anexo {anexo}, 6ª faixa: o {locais[0]} depende de o sublimite de R$ 3.600.000,00 ter sido excedido "
            f"no ano-calendário; informe `sublimite_excedido` ({FONTE_SEXTA_FAIXA})",
            codigo="SIMPLES_SUBLIMITE_NAO_INFORMADO",
        )
    if sublimite_excedido:
        raise NaoSuportado(
            f"não suportado: sublimite excedido ({FONTE_SUBLIMITE_EXCEDIDO})",
            codigo="SIMPLES_SUBLIMITE_EXCEDIDO_NAO_SUPORTADO",
            fonte_faltante=FONTE_SUBLIMITE_EXCEDIDO,
        )
    if len(locais) != 1 or locais[0] not in _TRIBUTOS_LOCAIS:
        raise FonteCorrompida(f"Anexo {anexo}, 6ª faixa: traço fora do ICMS/ISS ({locais})")
    local = locais[0]
    quinta = janela.faixas[anexo][4]
    pct_quinta = dict(janela.partilhas[anexo].faixas[5])[local]
    if quinta.numero != 5 or pct_quinta is None:
        raise FonteCorrompida(f"Anexo {anexo}: 5ª faixa sem alíquota ou sem percentual do {local}")
    fracao_quinta = aliquota_efetiva_fracao(quinta, receita)
    efetivo_local = fracao_quinta * Fraction(pct_quinta) / 100
    passos.append(
        f"3a. 6ª faixa ({FONTE_SEXTA_FAIXA}), sublimite não excedido: federais pela 6ª faixa; {local} = "
        f"[({_texto(receita)} x {_texto(quinta.aliquota_nominal)} / 100 - {_texto(quinta.valor_a_deduzir)}) / "
        f"{_texto(receita)} x 100] x {_texto(pct_quinta)} / 100 = {_pct(fracao_quinta)} x "
        f"{_texto(pct_quinta)} / 100 = {_pct(efetivo_local)}%"
    )
    return [
        (nome, efetivo_local if valor is None else fracao * Fraction(valor) / 100)
        for nome, valor in linha
    ]


def _teto_do_iss(
    anexo: str, faixa: int, efetivos: list[tuple[str, Fraction]], passos: list[str]
) -> list[tuple[str, Fraction]]:
    """ISS efetivo acima de 5%: fica em 5% e o excesso vai aos federais (Resolução CGSN 140/2018, art. 21, III, a).

    Na 5ª faixa dos Anexos III e IV a proporção é a da tabela da nota (*), `(Alíquota efetiva - 5%) x N%`; nas
    demais faixas, a dos próprios percentuais federais.
    """
    efetivo_iss = dict(efetivos).get("ISS")
    teto = Fraction(TETO_ISS)
    if efetivo_iss is None or efetivo_iss <= teto:
        return efetivos
    total = sum((efetivo for _, efetivo in efetivos), Fraction(0))
    nota = tabelas_do_teto_do_iss().get(anexo) if faixa == 5 else None
    if nota is not None:
        pesos = {nome: Fraction(pct) / 100 for nome, pct in nota.federais}
        regra = (
            f"nota (*) do Anexo {anexo}: alíquota efetiva {_pct(total)}% > {_texto(nota.limiar)}%; cada federal = "
            f"(alíquota efetiva - {_texto(nota.teto)}%) x "
            + ", ".join(f"{nome} {_texto(pct)}%" for nome, pct in nota.federais)
        )
    else:
        federais = {nome: efetivo for nome, efetivo in efetivos if nome != "ISS"}
        soma = sum(federais.values(), Fraction(0))
        pesos = {nome: efetivo / soma for nome, efetivo in federais.items()}
        regra = "excesso repartido na proporção dos percentuais federais da faixa"
    passos.append(
        f"3b. ISS efetivo {_pct(efetivo_iss)}% passa do teto de {_texto(TETO_ISS)}% ({FONTE_TETO_ISS}): ISS fixo em "
        f"{_texto(TETO_ISS)}%; {regra}"
    )
    return [
        (nome, teto if nome == "ISS" else (total - teto) * pesos[nome])
        for nome, efetivo in efetivos
    ]


def _efetivos(
    anexo: str,
    janela: TabelaSimples,
    faixa: Faixa,
    receita: Decimal,
    fracao: Fraction,
    sublimite_excedido: bool | None,
    passos: list[str],
) -> tuple[list[tuple[str, Fraction]], tuple[tuple[str, Decimal], ...] | None]:
    """Percentual efetivo de cada tributo e, quando a tabela vale sem alteração, os percentuais dela.

    A segunda posição é `None` quando a partilha deixou de ser a da tabela (6ª faixa ou teto do ISS).
    """
    tabela = janela.partilhas[anexo]
    linha = tabela.faixas[faixa.numero]
    ausentes = [nome for nome, valor in linha if valor is None]
    lc123 = janela.versao_regra == vigencia().versao_regra
    if ausentes and not lc123:
        raise _recusar_sem_percentual(anexo, faixa.numero, ausentes)
    if ausentes:
        efetivos = _sexta_faixa(anexo, janela, receita, fracao, sublimite_excedido, passos)
        return _teto_do_iss(anexo, faixa.numero, efetivos, passos), None
    percentuais = tuple((nome, valor) for nome, valor in linha if valor is not None)
    efetivos = [(nome, fracao * Fraction(pct) / 100) for nome, pct in percentuais]
    if lc123:
        ajustados = _teto_do_iss(anexo, faixa.numero, efetivos, passos)
        return ajustados, (percentuais if ajustados is efetivos else None)
    if tabela.tributo_com_teto is not None and tabela.teto_percentual is not None:
        efetivo_tributo = dict(efetivos)[tabela.tributo_com_teto]
        if efetivo_tributo > Fraction(tabela.teto_percentual):
            raise NaoSuportado(
                f"não suportado: {tabela.tributo_com_teto} efetivo de {_pct(efetivo_tributo)}% passa do "
                f"teto de {tabela.teto_percentual}% da nota (*) do Anexo {anexo}; falta fonte "
                f"({FONTE_ISS_EXCEDENTE})",
                codigo="SIMPLES_ISS_ACIMA_DO_TETO",
                fonte_faltante=FONTE_ISS_EXCEDENTE,
            )
    return efetivos, percentuais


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
    sublimite_excedido: bool | None = None,
) -> PreviaSimples:
    """Valor devido no mês e partilha por tributo, com memória, versão da regra e fontes.

    `sublimite_excedido` só é lido na 6ª faixa da LC 123: diz se a receita acumulada no ano-calendário passou do
    sublimite de R$ 3.600.000,00 (Resolução CGSN 140/2018, arts. 9º, §1º, 12 e 21, III, b).
    """
    identificador = anexo.upper()
    faixas(identificador)  # anexo inexistente para aqui, antes de qualquer conta
    data = competencia_de(competencia)
    janela = tabela_vigente(data)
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
    faixa = faixa_de(identificador, receita, janela.faixas[identificador])
    fracao = aliquota_efetiva_fracao(faixa, receita)
    ajustes: list[str] = []
    efetivos, percentuais = _efetivos(
        identificador, janela, faixa, receita, fracao, sublimite_excedido, ajustes
    )
    total = sum((efetivo for _, efetivo in efetivos), Fraction(0))
    efetiva = decimal_da_fracao(total)
    sem_arredondar = Fraction(mensal) * total / 100
    valor = arredondar_centavo(sem_arredondar)
    # A partilha reparte o valor já arredondado. Pela tabela, `valor x percentual / 100` é exato em `Decimal`.
    partes = (
        repartir(valor, percentuais)
        if percentuais is not None
        else repartir_efetivos(valor, efetivos)
    )
    exibida = efetiva_exibida(total)
    centavos_residuo = sum((parte.ajuste_residuo for parte in partes), Decimal("0.00"))

    fim = "sem fim" if janela.fim_exclusivo is None else f"{janela.fim_exclusivo:%Y-%m}"
    passos = (
        f"1. competência {data:%Y-%m} dentro da vigência [{janela.inicio:%Y-%m}, {fim}) da regra "
        f"{janela.versao_regra} ({janela.inicio_fonte})",
        f"2. faixa {faixa.numero} do Anexo {identificador}: RBT12 {_texto(receita)} entre "
        f"{_texto(faixa.de)} e {_texto(faixa.ate)}; alíquota nominal {_texto(faixa.aliquota_nominal)}%, "
        f"valor a deduzir {_texto(faixa.valor_a_deduzir)} (texto da lei: {' | '.join(faixa.texto_original)})",
        f"3. alíquota efetiva = ({_texto(receita)} x {_texto(faixa.aliquota_nominal)} / 100 - "
        f"{_texto(faixa.valor_a_deduzir)}) / {_texto(receita)} x 100 = {_pct(fracao)}%"
        + (
            ""
            if fracao == total
            else f"; somada a dos tributos (passos 3a/3b) = {_texto(efetiva)}%"
        )
        + f" (exibida com 4 casas: {_texto(exibida)}%)",
        *ajustes,
        f"4. valor devido = {_texto(mensal)} x {_texto(efetiva)} / 100 = "
        f"{_texto(decimal_da_fracao(sem_arredondar))} (fração exata {sem_arredondar.numerator}/"
        f"{sem_arredondar.denominator}) -> {_texto(valor)} (ROUND_HALF_UP no centavo, sobre a fração)",
        *(
            f"5.{indice}. {parte.tributo} = {_texto(valor)} x "
            + (
                f"{_texto(parte.percentual)} / 100"
                if percentuais is not None
                else f"{_pct(efetivo)}% / {_texto(efetiva)}% (participação {_texto(parte.percentual)}%)"
            )
            + f" = {_texto(parte.valor_exato)} -> {_texto(parte.valor)}"
            + (" (recebeu 0.01 do resíduo)" if parte.ajuste_residuo else "")
            for indice, (parte, (_, efetivo)) in enumerate(
                zip(partes, efetivos, strict=True), start=1
            )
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
        fontes=janela.fontes,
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
    "TabelaSimples",
    "TabelaTetoIss",
    "Vigencia",
    "calcular_previa",
    "competencia_de",
    "exigir_vigencia",
    "fontes",
    "montar_partilha",
    "montar_tabelas_do_teto",
    "montar_tabelas_lc214",
    "montar_vigencia",
    "partilhas",
    "repartir",
    "repartir_efetivos",
    "tabela_vigente",
    "tabelas_do_teto_do_iss",
    "tabelas_lc214",
    "vigencia",
]
