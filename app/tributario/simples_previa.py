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

O ISS acima do teto do ano segue a nota (*) do anexo: teto no ISS, diferença nos outros tributos. Com `fator_r`, o
anexo sai do fator (III ou V). `substituicao_tributaria` e `monofasico` valem para a receita inteira e tiram o ICMS e
os tributos concentrados. Com `receita_acumulada_ano` e `sublimite_estadual`, a parcela acima do sublimite e do
limite segue o art. 24 da Resolução CGSN 140/2018 (ADR 0044). Nesses casos o percentual de cada parte é a fração dela
no total devido, e não a da tabela.

Aqui há um anexo e uma receita. Vários tipos de receita, exportação, início de atividade e ano anterior ficam em
`simples_apuracao`, que também arredonda por tributo, como o PGDAS-D.

Recusa com erro estável (nunca resultado silencioso nem zero no lugar de ausência): anexo inexistente, competência
fora da vigência carregada, RBT12 na 6ª faixa ou acima do teto sem a receita acumulada no ano, sublimite sem ela,
ST ou monofásica em anexo de serviço, e o que de 2027 em diante depende de texto não versionado.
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
    LIMITE_ANUAL,
    REFORMA,
    SUBLIMITE_FACULTATIVO,
    SUBLIMITE_OBRIGATORIO,
    Percentuais,
    Trecho,
    anexo_do_fator,
    percentuais_efetivos,
    situacao_do_teto,
    somar_meses,
    trechos_do_mes,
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

_RE_COMPETENCIA: Final = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_RE_TETO: Final = re.compile(r"percentual efetivo máximo devido ao (\w+) será de (\d+(?:,\d+)?)%")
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
    raise SemTabelaVigente(
        f"não há tabela do Simples carregada para a competência {competencia:%Y-%m}: a da LC 123 vale até antes "
        f"de {janela.fim_exclusivo:%Y-%m} e a da LC 214/2025 começa em {tabelas_lc214()[0].inicio:%Y-%m}",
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
    reforma = competencia >= REFORMA
    aceitos = (
        (SUBLIMITE_OBRIGATORIO,) if reforma else (SUBLIMITE_OBRIGATORIO, SUBLIMITE_FACULTATIVO)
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
        trechos=trechos_do_mes(receita_mes, limite=limite, sublimite=teto, reforma=reforma),
        sublimite=sublimite,
        impedido=teto.vigente,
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
) -> tuple[Fraction, tuple[ParteTributo, ...]]:
    """Valor exato e partilha quando o percentual não é o da tabela: redistribuição, ST, monofásica ou excesso."""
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
    return sem_arredondar, _maior_resto(valor, partes)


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
) -> PreviaSimples:
    """Valor devido no mês e partilha por tributo, com memória, versão da regra e fontes."""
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
        reforma=data >= REFORMA,
    )
    excesso = _excesso(
        data,
        mensal,
        sublimite_estadual=sublimite_estadual,
        receita_acumulada_ano=receita_acumulada_ano,
    )
    if excesso is None:
        # Sem a receita do ano, a 6ª faixa e o que passa do teto são recusa: nada de supor que o ICMS continua no DAS.
        numero = faixa_de(identificador, receita, janela.faixas[identificador]).numero
        percentuais_da_faixa(identificador, numero, janela.partilhas[identificador])
        excesso = _Excesso()
    colunas = [nome for nome in janela.partilhas[identificador].colunas if nome not in fora]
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
                exigidos=colunas,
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
    if pela_tabela:
        sem_arredondar = Fraction(mensal) * fracao / 100
        # A partilha reparte o valor já arredondado: `valor x percentual / 100` é exato em `Decimal` (2 + 2 casas).
        partes = repartir(
            arredondar_centavo(sem_arredondar),
            percentuais_da_faixa(identificador, faixa.numero, janela.partilhas[identificador]),
        )
        conta = f"{_texto(mensal)} x {_texto(efetiva)} / 100"
    else:
        sem_arredondar, partes = _por_percentual_efetivo(mensal, trechos, fora)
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
        conta = f"{_texto(mensal)} x soma dos percentuais efetivos"
    valor = arredondar_centavo(sem_arredondar)
    centavos_residuo = sum((parte.ajuste_residuo for parte in partes), Decimal("0.00"))

    fim = "sem fim" if janela.fim_exclusivo is None else f"{janela.fim_exclusivo:%Y-%m}"
    passos = (
        f"1. competência {data:%Y-%m} dentro da vigência [{janela.inicio:%Y-%m}, {fim}) da regra "
        f"{janela.versao_regra} ({janela.inicio_fonte})",
        f"2. faixa {faixa.numero} do Anexo {identificador}: RBT12 {_texto(receita)} entre "
        f"{_texto(faixa.de)} e {_texto(faixa.ate)}; alíquota nominal {_texto(faixa.aliquota_nominal)}%, "
        f"valor a deduzir {_texto(faixa.valor_a_deduzir)} (texto da lei: {' | '.join(faixa.texto_original)})",
        f"3. alíquota efetiva = ({_texto(receita)} x {_texto(faixa.aliquota_nominal)} / 100 - "
        f"{_texto(faixa.valor_a_deduzir)}) / {_texto(receita)} x 100 = {_texto(efetiva)}% "
        f"(exibida com 4 casas: {_texto(exibida)}%)",
        *(f"3.{indice}. {nota}" for indice, nota in enumerate(notas, start=1)),
        f"4. valor devido = {conta} = "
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
    "Vigencia",
    "calcular_previa",
    "competencia_de",
    "exigir_vigencia",
    "fontes",
    "montar_partilha",
    "montar_tabelas_lc214",
    "montar_vigencia",
    "partilhas",
    "percentuais_da_faixa",
    "repartir",
    "tabela_vigente",
    "tabelas_lc214",
    "vigencia",
]
