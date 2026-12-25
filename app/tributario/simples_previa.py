"""Prévia do Simples Nacional: valor devido do mês, partilha por tributo, vigência e memória de cálculo.

Entradas do chamador: anexo (I a V), competência (`AAAA-MM`), RBT12 e receita bruta do mês. O anexo não é
deduzido (depende da atividade, que é fato do contribuinte). Tudo o que é número de lei vem de arquivo:

- alíquota nominal e valor a deduzir: `sources/oficiais/lc123/simples-anexos-I-a-V.json`;
- percentual de repartição por tributo: `sources/oficiais/lc123/simples-partilha-anexos-I-a-V.json`;
- janela de vigência por competência: `sources/oficiais/lc123/simples-vigencia.json`.

Os três têm sha256 no `sources/manifest.yaml`, conferido por teste, e o resultado devolve o hash de cada um.

Da incidência da CBS e do IBS em diante (`app.tributario.incidencia`) valem os Anexos I a V da Resolução CGSN 140/2018 na redação da Resolução CGSN 196/2026, com CBS e
IBS na partilha: alíquota, valor a deduzir e partilha por vigência (2027-2028, 2029, 2030, 2031, 2032 e 2033 em
diante) vêm de `sources/oficiais/simples-completo-2026-12-17/simples-anexos-cgsn-196.json`, extraído dos PDF por
`scripts/extrair_simples_cgsn196.py`. A lei (Anexos XVIII a XXII da LC 214/2025, art. 519) tem os mesmos números,
menos um: a alíquota nominal da 6ª faixa do Anexo I de 2029 em diante (ADR 0044). A conta e a partilha são as mesmas.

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

O ISS acima do teto do ano segue a nota (*) do anexo: teto no ISS, diferença nos outros tributos. Com `fator_r`, o
anexo sai do fator (III ou V). `substituicao_tributaria` e `monofasico` valem para a receita inteira e tiram o ICMS e
os tributos concentrados. Com `receita_acumulada_ano` e `sublimite_estadual`, a parcela acima do sublimite e do
limite segue o art. 24 da Resolução CGSN 140/2018 (ADR 0044). Nesses casos o percentual de cada parte é a fração dela
no total devido, e não a da tabela.

Aqui há um anexo e uma receita. Vários tipos de receita, exportação, início de atividade e ano anterior ficam em
`simples_apuracao`, que também arredonda por tributo, como o PGDAS-D.

Recusa com erro estável (nunca resultado silencioso nem zero no lugar de ausência): anexo inexistente, competência
fora da vigência carregada, RBT12 na 6ª faixa ou acima do teto sem a receita acumulada no ano, sublimite sem ela e
ST ou monofásica em anexo de serviço.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_DOWN, Decimal
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

from app.tributario import incidencia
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
    arredondar,
    arredondar_centavo,
    decimal_da_fracao,
    decimal_de,
    dinheiro_de,
    efetiva_exibida,
    faixa_de,
    faixas,
    montar_faixas,
)
from app.tributario.simples import (
    ARQUIVO as ARQUIVO_ANEXOS,
)
from app.tributario.simples_regras import (
    AVISO_EXCEDENTE_SEM_ISS,
    LIMITE_ANUAL,
    LOCAIS,
    SUBLIMITE_FACULTATIVO,
    SUBLIMITE_OBRIGATORIO,
    TETO_ISS,
    Percentuais,
    Trecho,
    anexo_do_fator,
    aviso_da_transicao,
    percentuais_efetivos,
    recusar_divergencia,
    situacao_do_teto,
    somar_meses,
    trechos_do_mes,
)

PASTA: Final = ARQUIVO_ANEXOS.parent
ARQUIVO_PARTILHA: Final = PASTA / "simples-partilha-anexos-I-a-V.json"
ARQUIVO_VIGENCIA: Final = PASTA / "simples-vigencia.json"
#: Anexos I a V da Resolução CGSN 140/2018 de 2027 em diante (Resolução CGSN 196/2026), extraídos dos PDF por
#: `scripts/extrair_simples_cgsn196.py`; o teste refaz a extração e compara com a lei, célula a célula.
ARQUIVO_DE_2027_ROTULO: Final = (
    "sources/oficiais/simples-completo-2026-12-17/simples-anexos-cgsn-196.json"
)
ARQUIVO_DE_2027: Final = RAIZ / ARQUIVO_DE_2027_ROTULO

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

FONTE_FATOR_R: Final = (
    "LC 123/2006, art. 18 §§5º-J e 5º-M: o fator R só decide entre os Anexos III e V"
)
FONTE_SUBLIMITE: Final = (
    "receita_acumulada_ano (do início do ano até o mês, inclusive): sem ela não há como aplicar o sublimite (LC "
    "123/2006, art. 13-A; Res. CGSN 140/2018, art. 24)"
)
FONTE_SEGREGACAO: Final = "LC 123/2006, art. 18 §4º-A, I: ST do ICMS e tributação monofásica são de mercadoria (Anexos I e II)"
FONTE_FAIXA_SEM_PERCENTUAL: Final = (
    "receita_acumulada_ano e sublimite_estadual: a 6ª faixa não traz percentual, e o cálculo depende de o sublimite "
    "da LC 123/2006, art. 13-A, ter sido excedido ou não"
)
FONTE_SEXTA_FAIXA: Final = (
    "Resolução CGSN 140/2018, art. 21, III, b, e IV (com o IBS devido, redação da Resolução CGSN "
    "190/2026); LC 123/2006, art. 13-A"
)
FONTE_SUBLIMITE_EXCEDIDO: Final = (
    "Resolução CGSN 140/2018, art. 24 (parcela da receita que excede o sublimite): o cálculo pede a receita "
    "acumulada no ano; informe receita_acumulada_ano e sublimite_estadual no lugar de sublimite_excedido, ou use "
    "POST /v1/tributario/simples/apuracao"
)
#: HTML da LC 123 de onde saíram os anexos; a nota (*) dos Anexos III e IV é lida dele e conferida com
#: `simples_regras.REDISTRIBUICAO_ISS` (`tests/test_simples_teto_sexta_faixa.py`).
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
    #: `None`: a tabela vale sem data de fim (de 2033 em diante).
    fim_exclusivo: date | None
    inicio_fonte: str
    fim_fonte: str
    faixas: dict[str, tuple[Faixa, ...]]
    partilhas: dict[str, AnexoPartilha]
    fontes: tuple[Fonte, ...]
    #: Início da incidência, quando adiado para depois do `inicio` da tabela (`app.tributario.incidencia`).
    adiada_para: date | None = None

    @property
    def vigora_desde(self) -> date:
        return self.adiada_para or self.inicio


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
    #: Soma dos percentuais efetivos dos tributos no DAS: a que multiplica a receita (difere da efetiva na 6ª faixa,
    #: no teto do ISS, no excesso de sublimite ou limite, na ST e na monofásica).
    aliquota_aplicada: Decimal
    aliquota_aplicada_exata: Decimal
    valor_devido: Decimal
    partilha: tuple[ParteTributo, ...]
    passos: tuple[str, ...]
    versao_regra: str
    vigencia_inicio: date
    vigencia_fim_exclusivo: date | None
    fontes: tuple[Fonte, ...]
    formula: str = FORMULA
    regra_arredondamento: str = REGRA_ARREDONDAMENTO
    #: Leitura da norma sem confirmação em fonte oficial que entrou no valor.
    avisos: tuple[str, ...] = ()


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


FONTE_DO_ADIAMENTO: Final = Fonte(
    documento=incidencia.DOCUMENTO,
    referencia="itens 1 e 2: CBS, IBS e IS incidem a partir de 01/03/2027; PIS/Cofins e IPI no regime atual até 28/02/2027",
    arquivo=incidencia.ARQUIVO,
    sha256=incidencia.SHA256,
)


def exigir_vigencia(competencia: date) -> Vigencia:
    """Janela da LC 123, que vai até o início da incidência da CBS e do IBS; antes dela não há tabela carregada."""
    janela = vigencia()
    if janela.fim_exclusivo == incidencia.INICIO_PREVISTO_NA_LEI:
        janela = replace(
            janela,
            fim_exclusivo=incidencia.INICIO_DA_INCIDENCIA,
            fim_fonte=f"{janela.fim_fonte}; adiado pelo {incidencia.DOCUMENTO}",
        )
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
        fontes=(*fontes(), FONTE_DO_ADIAMENTO),
    )


def _data(texto: str | None) -> date | None:
    return None if texto is None else date.fromisoformat(texto)


def montar_tabelas_de_2027(bruto: dict[str, Any]) -> tuple[TabelaSimples, ...]:
    """Uma tabela por vigência da partilha, com as alíquotas da vigência que a contém (Res. CGSN 196/2026).

    Vigência que não casa entre os anexos, buraco entre vigências ou partilha sem alíquota é `FonteCorrompida`.
    """
    anexos: dict[str, Any] = bruto["anexos"]
    janelas = [(p["inicio"], p["fim_exclusivo"]) for p in anexos["I"]["partilhas"]]
    tabelas: list[TabelaSimples] = []
    anterior: date | None = None
    for inicio_texto, fim_texto in janelas:
        inicio, fim = date.fromisoformat(inicio_texto), _data(fim_texto)
        if anterior is not None and inicio != anterior:
            raise FonteCorrompida(f"Anexos de 2027: vigência {inicio} não continua {anterior}")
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
                    f"Anexo {anexo} sem partilha ou alíquota para a vigência {inicio}"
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
                versao_regra=f"CGSN196-ANEXOS-I-V-{inicio:%Y}{sufixo}",
                inicio=inicio,
                fim_exclusivo=fim,
                inicio_fonte=f"Resolução CGSN 196/2026, art. 3º, Anexos I a V ({referencia})",
                fim_fonte=(
                    "sem fim: última tabela dos Anexos I a V"
                    if fim is None
                    else f"Resolução CGSN 196/2026, Anexos I a V: tabela seguinte a partir de {fim:%Y}"
                ),
                faixas=por_faixa,
                partilhas=montar_partilha({"anexos": por_partilha}),
                fontes=_fontes_de_2027(referencia),
            )
        )
    return tuple(tabelas)


def _fontes_de_2027(referencia: str) -> tuple[Fonte, ...]:
    return (
        Fonte(
            documento=LC214.documento,
            referencia="art. 18 §1º-A da LC 123/2006; art. 519 e Anexos XVIII a XXII da LC 214/2025 (a partir de 2027, "
            "art. 544, III), a que os anexos da resolução dão execução",
            arquivo=LC214.arquivo,
            sha256=LC214.sha256,
        ),
        Fonte(
            documento="Anexos I a V da Resolução CGSN 196/2026, extraídos (scripts/extrair_simples_cgsn196.py)",
            referencia=f"alíquota nominal, valor a deduzir e repartição dos tributos, {referencia}",
            arquivo=ARQUIVO_DE_2027_ROTULO,
            sha256=_sha256(ARQUIVO_DE_2027),
        ),
    )


@lru_cache(maxsize=1)
def tabelas_de_2027() -> tuple[TabelaSimples, ...]:
    return montar_tabelas_de_2027(json.loads(ARQUIVO_DE_2027.read_text(encoding="utf-8")))


def tabela_vigente(competencia: date) -> TabelaSimples:
    """Tabela da competência: LC 123 (Anexos I a V) até o início da incidência da CBS e do IBS; Resolução CGSN 196/2026
    dela em diante."""
    janela = exigir_vigencia(competencia)
    if competencia < janela.fim_exclusivo:
        return _tabela_lc123(janela)
    tabelas = tabelas_de_2027()
    for tabela in tabelas:
        if tabela.inicio <= competencia and (
            tabela.fim_exclusivo is None or competencia < tabela.fim_exclusivo
        ):
            if tabela.inicio >= janela.fim_exclusivo:
                return tabela
            return replace(
                tabela,
                adiada_para=janela.fim_exclusivo,
                inicio_fonte=f"{tabela.inicio_fonte}; início adiado pelo {incidencia.DOCUMENTO}",
                fontes=(*tabela.fontes, FONTE_DO_ADIAMENTO),
            )
    inicio = f"começa em {tabelas[0].inicio:%Y-%m}" if tabelas else "não foi carregada"
    raise SemTabelaVigente(
        f"não há tabela do Simples carregada para a competência {competencia:%Y-%m}: a da LC 123 vale até antes "
        f"de {janela.fim_exclusivo:%Y-%m} e a da Resolução CGSN 196/2026 {inicio}",
        fonte_faltante=f"tabela vigente em {competencia:%Y-%m}, entre as duas carregadas",
    )


def _anexo_pelo_fator(anexo: str, fator_r: Decimal | str) -> str:
    """Anexo III ou V pelo Fator R já calculado (Res. CGSN 140/2018, art. 25, §1º, V)."""
    fator = decimal_de(fator_r, rotulo="fator R")
    if fator < 0:
        raise SimplesInvalido(f"fator R não pode ser negativo: {fator}")
    if anexo not in ("III", "V"):
        raise NaoSuportado(
            f"não suportado: fator R com o Anexo {anexo} ({FONTE_FATOR_R})",
            codigo="SIMPLES_FATOR_R_NAO_SUPORTADO",
            fonte_faltante=FONTE_FATOR_R,
        )
    return anexo_do_fator(Fraction(fator))


def _tributos_fora(
    anexo: str, *, substituicao_tributaria: bool, monofasico: bool, reforma: bool
) -> frozenset[str]:
    """Tributos que a ST do ICMS e a tributação monofásica tiram do DAS."""
    fora: set[str] = set()
    for pedido, codigo, nomes in (
        (substituicao_tributaria, "SIMPLES_ST_NAO_SUPORTADA", {"ICMS"}),
        (
            monofasico,
            "SIMPLES_MONOFASICO_NAO_SUPORTADO",
            {"CBS", "IBS"} if reforma else {"PIS/Pasep", "Cofins"},
        ),
    ):
        if not pedido:
            continue
        if anexo not in ("I", "II"):
            raise NaoSuportado(
                f"não suportado: substituição tributária do ICMS ou receita monofásica no Anexo {anexo} "
                f"({FONTE_SEGREGACAO})",
                codigo=codigo,
                fonte_faltante=FONTE_SEGREGACAO,
            )
        fora |= nomes
    return frozenset(fora)


@dataclass(frozen=True, slots=True)
class _Excesso:
    """Trechos da receita do mês diante do sublimite e do limite."""

    trechos: tuple[tuple[Trecho, Fraction], ...] = ((Trecho.NORMAL, Fraction(1)),)
    sublimite: Decimal = SUBLIMITE_OBRIGATORIO
    impedido: bool = False


def _excesso(
    competencia: date,
    receita_mes: Decimal,
    *,
    sublimite_estadual: Decimal | str | None,
    receita_acumulada_ano: Decimal | str | None,
) -> _Excesso | None:
    """Posição do ano pela receita acumulada; `None` sem ela. O ano anterior e o de início são da apuração."""
    if receita_acumulada_ano is None:
        if sublimite_estadual is None:
            return None
        raise NaoSuportado(
            f"não suportado: sublimite sem {FONTE_SUBLIMITE}",
            codigo="SIMPLES_SUBLIMITE_NAO_SUPORTADO",
            fonte_faltante=FONTE_SUBLIMITE,
        )
    # O sublimite é do ano-calendário: o facultativo acaba no ano da incidência (LC 123/2006, art. 13-A).
    aceitos = (
        (SUBLIMITE_OBRIGATORIO,)
        if competencia.year >= incidencia.INICIO_DA_INCIDENCIA.year
        else (SUBLIMITE_OBRIGATORIO, SUBLIMITE_FACULTATIVO)
    )
    if (
        sublimite_estadual is None
        or (sublimite := decimal_de(sublimite_estadual, rotulo="sublimite estadual")) not in aceitos
    ):
        raise SimplesInvalido(
            f"sublimite_estadual {sublimite_estadual}: informe {' ou '.join(map(str, aceitos))} (LC 123/2006, arts. "
            "13-A e 19)",
            codigo="SIMPLES_SUBLIMITE_INVALIDO",
        )
    acumulado = dinheiro_de(receita_acumulada_ano, rotulo="receita acumulada no ano")
    antes = acumulado - receita_mes
    if antes < 0 or (competencia.month == 1 and antes != 0):
        raise SimplesInvalido(
            f"receita acumulada no ano {acumulado} não fecha com a receita do mês {receita_mes}",
            codigo="SIMPLES_RECEITA_ACUMULADA_INVALIDA",
        )
    limite, teto = (
        situacao_do_teto(
            valor,
            competencia=competencia,
            inicio=date(competencia.year - 2, 1, 1),
            no_ano=[(somar_meses(competencia, -1), antes), (competencia, receita_mes)],
            ano_anterior=Decimal("0"),
        )
        for valor in (LIMITE_ANUAL, sublimite)
    )
    if limite.vigente:
        raise SimplesInvalido(
            f"excluída do Simples Nacional: {limite.motivo} (Res. CGSN 140/2018, art. 2º, §3º, I)",
            codigo="SIMPLES_EXCLUIDA_PELO_LIMITE",
        )
    return _Excesso(
        trechos=trechos_do_mes(
            receita_mes,
            limite=limite,
            sublimite=teto,
            reforma=incidencia.ha_incidencia(competencia),
        ),
        sublimite=sublimite,
        impedido=teto.vigente,
    )


def _sexta_faixa_sem_acumulado(
    anexo: str, janela: TabelaSimples, *, sublimite_excedido: bool | None
) -> str:
    """6ª faixa sem a receita acumulada no ano: o chamador diz se o sublimite foi excedido.

    `False`: federais pela 6ª faixa e ICMS, ISS e (quando devido) IBS pela fórmula da 5ª, como na apuração
    (`percentuais_efetivos`). `True`: o art. 24 precisa da receita acumulada, que aqui não veio. Ausente: recusa.
    Traço fora dos tributos locais, ou 5ª faixa sem percentual deles, é `FonteCorrompida`, nunca conta. Devolve a
    linha da memória de cálculo.
    """
    partilha = janela.partilhas[anexo]
    locais = [nome for nome, valor in partilha.faixas[6] if valor is None]
    if sublimite_excedido is None:
        raise SimplesInvalido(
            f"Anexo {anexo}, 6ª faixa: o percentual de {', '.join(locais)} depende de o sublimite de R$ 3.600.000,00 "
            f"ter sido excedido no ano-calendário; informe `sublimite_excedido` ou `receita_acumulada_ano` com "
            f"`sublimite_estadual` ({FONTE_SEXTA_FAIXA})",
            codigo="SIMPLES_SUBLIMITE_NAO_INFORMADO",
        )
    if sublimite_excedido:
        raise NaoSuportado(
            f"não suportado: sublimite excedido sem a receita acumulada no ano ({FONTE_SUBLIMITE_EXCEDIDO})",
            codigo="SIMPLES_SUBLIMITE_EXCEDIDO_NAO_SUPORTADO",
            fonte_faltante=FONTE_SUBLIMITE_EXCEDIDO,
        )
    if not locais or not set(locais) <= LOCAIS:
        raise FonteCorrompida(f"Anexo {anexo}, 6ª faixa: traço fora do ICMS/ISS ({locais})")
    quinta = dict(partilha.faixas[5])
    if janela.faixas[anexo][4].numero != 5 or any(quinta.get(nome) is None for nome in locais):
        raise FonteCorrompida(f"Anexo {anexo}: 5ª faixa sem alíquota ou sem percentual de {locais}")
    return (
        f"6ª faixa com sublimite não excedido (sublimite_excedido=false): federais pela 6ª faixa e "
        f"{', '.join(locais)} pela fórmula da 5ª ({FONTE_SEXTA_FAIXA})"
    )


def percentuais_da_faixa(
    anexo: str, faixa: int, tabela: AnexoPartilha
) -> tuple[tuple[str, Decimal], ...]:
    """Percentuais da faixa; traço ou célula vazia na tabela (null) é recusa, nunca zero: quem tem a receita
    acumulada no ano usa `percentuais_efetivos`.

    `tabela` é a partilha do anexo na vigência da competência (obrigatória: não há tabela implícita).
    """
    linha = tabela.faixas[faixa]
    ausentes = [nome for nome, valor in linha if valor is None]
    if ausentes:
        raise NaoSuportado(
            f"não suportado: Anexo {anexo}, faixa {faixa} não tem percentual para {ausentes} na tabela da "
            f"lei (traço); falta informar {FONTE_FAIXA_SEM_PERCENTUAL}",
            codigo="SIMPLES_FAIXA_SEM_PERCENTUAL",
            fonte_faltante=FONTE_FAIXA_SEM_PERCENTUAL,
        )
    return tuple((nome, valor) for nome, valor in linha if valor is not None)


def repartir(
    total: Decimal, percentuais: Sequence[tuple[str, Decimal]]
) -> tuple[ParteTributo, ...]:
    """Maior resto: trunca cada parte ao centavo e dá o resíduo, um centavo por vez, às maiores frações."""
    return _maior_resto(total, [(nome, pct, total * pct / PERCENTUAL) for nome, pct in percentuais])


def _maior_resto(
    total: Decimal, exatos: Sequence[tuple[str, Decimal, Decimal]]
) -> tuple[ParteTributo, ...]:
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


def _por_percentual_efetivo(
    mensal: Decimal, trechos: Sequence[tuple[Fraction, Percentuais]], fora: frozenset[str]
) -> tuple[Fraction, Fraction, tuple[ParteTributo, ...], dict[str, Fraction]]:
    """Taxa aplicada, valor exato e partilha quando o percentual não é o da tabela: redistribuição, ST, monofásica
    ou excesso. A taxa é a soma dos percentuais efetivos dos tributos no DAS, ponderada pela razão de cada trecho. No fim, a fração de
    cada tributo no total: o percentual da parte é ela com 4 casas, e só a fração refaz a conta."""
    exatos: dict[str, Fraction] = {}
    for razao, percentuais in trechos:
        for nome, percentual in percentuais.tributos.items():
            if nome not in fora:
                exatos[nome] = exatos.get(nome, Fraction(0)) + percentual * razao
    taxa = sum(exatos.values(), Fraction(0))
    sem_arredondar = Fraction(mensal) * taxa / 100
    valor = arredondar_centavo(sem_arredondar)
    partes = [
        (nome, arredondar(parte / taxa * 100, 4), decimal_da_fracao(Fraction(valor) * parte / taxa))
        for nome, parte in exatos.items()
    ]
    fracoes = {nome: parte / taxa for nome, parte in exatos.items()}
    return taxa, sem_arredondar, _maior_resto(valor, partes), fracoes


def _fator(parte: ParteTributo, fracoes: dict[str, Fraction]) -> str:
    """Fator que refaz a conta da parte: o percentual da tabela, ou a fração quando ele só cabe arredondado."""
    if parte.tributo not in fracoes:
        return f"{_texto(parte.percentual)} / 100"
    fracao = fracoes[parte.tributo]
    return f"{fracao.numerator}/{fracao.denominator} ({_texto(parte.percentual)}% com 4 casas)"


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
    receita_acumulada_ano: Decimal | str | None = None,
    sublimite_excedido: bool | None = None,
) -> PreviaSimples:
    """Valor devido no mês e partilha por tributo, com memória, versão da regra e fontes.

    `sublimite_excedido` só é lido na 6ª faixa, sem `receita_acumulada_ano`: diz se a receita acumulada no
    ano-calendário passou do sublimite de R$ 3.600.000,00 (Res. CGSN 140/2018, arts. 9º, §1º, 12 e 21, III, b). Com
    a receita acumulada a prévia decide sozinha, e informar os dois é recusa.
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
    notas: list[str] = []
    if fator_r is not None:
        identificador = _anexo_pelo_fator(identificador, fator_r)
        notas.append(
            f"fator R {_texto(Decimal(fator_r))}: Anexo {identificador} (corte de 0,28; Res. CGSN 140/2018, art. 26)"
        )
    fora = _tributos_fora(
        identificador,
        substituicao_tributaria=substituicao_tributaria,
        monofasico=monofasico,
        reforma=incidencia.ha_incidencia(data),
    )
    excesso = _excesso(
        data,
        mensal,
        sublimite_estadual=sublimite_estadual,
        receita_acumulada_ano=receita_acumulada_ano,
    )
    if excesso is not None and sublimite_excedido is not None:
        raise SimplesInvalido(
            "informe sublimite_excedido ou receita_acumulada_ano, não os dois: com a receita acumulada a prévia "
            "decide se o sublimite foi excedido (Res. CGSN 140/2018, arts. 12 e 24)",
            codigo="SIMPLES_SUBLIMITE_INVALIDO",
        )
    if excesso is None:
        # Sem a receita do ano, a 6ª faixa depende do que o chamador diz do sublimite; acima do teto é recusa.
        numero = faixa_de(identificador, receita, janela.faixas[identificador]).numero
        if numero == janela.faixas[identificador][-1].numero:
            recusar_divergencia(janela, identificador, janela.faixas[identificador][-1])
            notas.append(
                _sexta_faixa_sem_acumulado(
                    identificador, janela, sublimite_excedido=sublimite_excedido
                )
            )
        else:
            percentuais_da_faixa(identificador, numero, janela.partilhas[identificador])
        excesso = _Excesso()
    trechos = [
        (
            razao,
            percentuais_efetivos(
                janela,
                identificador,
                Fraction(receita),
                trecho=trecho,
                sublimite=excesso.sublimite,
                impedido=excesso.impedido,
            ),
        )
        for trecho, razao in excesso.trechos
    ]
    faixa, fracao = trechos[0][1].faixa, trechos[0][1].aliquota_efetiva
    efetiva = decimal_da_fracao(fracao)
    exibida = efetiva_exibida(fracao)
    pela_tabela = (
        not fora
        and excesso.trechos == _Excesso().trechos
        and not excesso.impedido
        and not trechos[0][1].iss_excedente
        and faixa is not janela.faixas[identificador][-1]
    )
    fracoes: dict[str, Fraction] = {}
    if pela_tabela:
        aplicada = fracao
        sem_arredondar = Fraction(mensal) * aplicada / 100
        # A partilha reparte o valor já arredondado: `valor x percentual / 100` é exato em `Decimal` (2 + 2 casas).
        partes = repartir(
            arredondar_centavo(sem_arredondar),
            percentuais_da_faixa(identificador, faixa.numero, janela.partilhas[identificador]),
        )
        origem = "alíquota efetiva (passo 3)"
    else:
        aplicada, sem_arredondar, partes, fracoes = _por_percentual_efetivo(mensal, trechos, fora)
        for razao, percentuais in trechos:
            notas.append(
                f"receita {_texto(arredondar_centavo(Fraction(mensal) * razao))}: "
                + "; ".join(percentuais.passos)
            )
        if fora:
            notas.append(f"fora do DAS: {', '.join(sorted(fora))} (LC 123/2006, art. 18, §4º-A, I)")
        if excesso.impedido:
            notas.append(
                "sublimite excedido em mais de 20%: ICMS, ISS e IBS recolhidos direto ao ente"
            )
        origem = "soma dos percentuais efetivos dos tributos no DAS" + (
            ", ponderada pela razão de cada trecho" if len(trechos) > 1 else ""
        )
    valor = arredondar_centavo(sem_arredondar)
    aplicada_exata = decimal_da_fracao(aplicada)
    cortada = (
        ""
        if Fraction(aplicada_exata) == aplicada
        else ", usada na conta; o decimal tem 28 algarismos"
    )
    avisos = (
        (AVISO_EXCEDENTE_SEM_ISS,)
        if excesso.impedido and any(percentuais.iss_excedente for _, percentuais in trechos)
        else ()
    ) + aviso_da_transicao(data)
    centavos_residuo = sum((parte.ajuste_residuo for parte in partes), Decimal("0.00"))

    fim = "sem fim" if janela.fim_exclusivo is None else f"{janela.fim_exclusivo:%Y-%m}"
    passos = (
        f"1. competência {data:%Y-%m} dentro da vigência [{janela.vigora_desde:%Y-%m}, {fim}) da regra "
        f"{janela.versao_regra} ({janela.inicio_fonte})",
        f"2. faixa {faixa.numero} do Anexo {identificador}: RBT12 {_texto(receita)} entre "
        f"{_texto(faixa.de)} e {_texto(faixa.ate)}; alíquota nominal {_texto(faixa.aliquota_nominal)}%, "
        f"valor a deduzir {_texto(faixa.valor_a_deduzir)} (texto da lei: {' | '.join(faixa.texto_original)})",
        f"3. alíquota efetiva = ({_texto(receita)} x {_texto(faixa.aliquota_nominal)} / 100 - "
        f"{_texto(faixa.valor_a_deduzir)}) / {_texto(receita)} x 100 = {_texto(efetiva)}% "
        f"(exibida com 4 casas: {_texto(exibida)}%)",
        *(f"3.{indice}. {nota}" for indice, nota in enumerate(notas, start=1)),
        f"4. alíquota aplicada = {origem} = {_texto(aplicada_exata)}% (fração exata {aplicada.numerator}/"
        f"{aplicada.denominator}{cortada}); valor devido = {_texto(mensal)} x {_texto(aplicada_exata)} / 100 = "
        f"{_texto(decimal_da_fracao(sem_arredondar))} (fração exata {sem_arredondar.numerator}/"
        f"{sem_arredondar.denominator}) -> {_texto(valor)} (ROUND_HALF_UP no centavo, sobre a fração)",
        *(
            f"5.{indice}. {parte.tributo} = {_texto(valor)} x {_fator(parte, fracoes)} = "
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
        aliquota_aplicada=efetiva_exibida(aplicada),
        aliquota_aplicada_exata=aplicada_exata,
        valor_devido=valor,
        partilha=partes,
        passos=passos,
        versao_regra=janela.versao_regra,
        vigencia_inicio=janela.vigora_desde,
        vigencia_fim_exclusivo=janela.fim_exclusivo,
        fontes=janela.fontes,
        avisos=avisos,
    )


__all__ = [
    "FONTE_FORMULA",
    "FORMULA",
    "REGRA_ARREDONDAMENTO",
    "TETO_ISS",
    "AnexoPartilha",
    "Fonte",
    "FonteCorrompida",
    "ParteTributo",
    "PreviaSimples",
    "TabelaSimples",
    "Vigencia",
    "calcular_previa",
    "competencia_de",
    "exigir_vigencia",
    "fontes",
    "montar_partilha",
    "montar_tabelas_de_2027",
    "montar_tabelas_do_teto",
    "montar_vigencia",
    "partilhas",
    "percentuais_da_faixa",
    "repartir",
    "tabela_vigente",
    "tabelas_de_2027",
    "tabelas_do_teto_do_iss",
    "vigencia",
]
