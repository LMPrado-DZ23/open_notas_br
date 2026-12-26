"""Tabelas do Imposto Seletivo (IT 2026.004 v1.00): CST-IS, cClassTribIS e NCM com EX TIPI, por data do fato gerador.

Os dados saem das planilhas do Portal da NF-e por `scripts/extrair_imposto_seletivo.py` (`--check` no gate). Duas datas
convivem, e cada uma rege uma coisa:

- 02/02/2027: a Lei 15.588/2026 produz efeitos (art. 40, III) e as tabelas passam a valer (`dIniVig`);
- 01/03/2027: começam a incidência e a obrigação de destacar (comunicado conjunto RFB/CGIBS de 23/12/2026,
  `app.tributario.incidencia`).

Entre as duas, a classificação se consulta e se confere, e `aviso_da_incidencia` diz que ainda não se destaca. Este módulo
**não calcula** o imposto: alíquota que a tabela não traz (veículos) volta `None` com a regra, nunca zero.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, fields
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

from app.tributario import incidencia

ARQUIVO: Final = Path(__file__).parent / "data" / "imposto_seletivo.json"
#: Lei 15.588/2026, art. 31: a lei nova "estabelecerá as alíquotas do IS aplicáveis a partir de 1º de janeiro de 2028".
ALIQUOTAS_DA_LEI_NOVA: Final = date(2028, 1, 1)
#: CST que tributam o item: só neles o NCM tem de estar na tabela de produtos.
CST_TRIBUTADO: Final = frozenset({"000", "200"})


@dataclass(frozen=True, slots=True)
class Classificacao:
    codigo: str
    cst: str
    nome: str
    descricao: str
    fundamento_lc_214: str | None
    fundamento_lei_15588: str | None
    #: Prefixos de NCM; `None` quando a tabela diz "todos" e vazia quando diz "não se aplica".
    ncms: tuple[str, ...] | None
    tipo_aliquota: str
    #: Só quando a alíquota é da classificação (concursos de prognósticos), e não do produto.
    aliquota: str | None
    percentual_reducao: str | None
    regra_reducao: str | None
    base_de_calculo: str | None
    tributacao_regular: bool
    #: Do CST-IS: se o grupo do imposto e o de redução acompanham o código.
    exige_grupo: bool
    exige_reducao: bool
    documentos: frozenset[str]
    inicio_vigencia: str
    fim_vigencia: str | None


@dataclass(frozen=True, slots=True)
class Produto:
    ncm: str
    ex_tipi: str | None
    descricao: str
    #: Alíquota ad valorem (%); `None` quando a tabela traz só a regra.
    aliquota: str | None
    regra_aliquota: str | None
    #: R$ por `unidade`.
    aliquota_especifica: str | None
    unidade: str | None
    fator_na_importacao: str
    base_de_calculo: str | None
    exige_teor_alcoolico: bool
    inicio_vigencia: str
    fim_vigencia: str | None


@dataclass(frozen=True, slots=True)
class Motivo:
    codigo: str
    campo: str
    texto: str


@lru_cache(maxsize=1)
def _dados() -> dict[str, Any]:
    return json.loads(ARQUIVO.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _classificacoes() -> dict[str, Classificacao]:
    por_cst = {c["cst"]: c for c in _dados()["cst"]}
    return {
        c["codigo"]: Classificacao(
            **{
                **c,
                "ncms": None if c["ncms"] is None else tuple(c["ncms"]),
                "documentos": frozenset(c["documentos"]),
                "exige_grupo": por_cst[c["cst"]]["exige_grupo"],
                "exige_reducao": por_cst[c["cst"]]["exige_reducao"],
            }
        )
        for c in _dados()["classificacoes"]
    }


@lru_cache(maxsize=1)
def _produtos() -> tuple[Produto, ...]:
    nomes = [campo.name for campo in fields(Produto)]
    return tuple(Produto(**{nome: p[nome] for nome in nomes}) for p in _dados()["produtos"])


def _vigente(registro: Classificacao | Produto, quando: date) -> bool:
    momento = quando.isoformat()
    fim = registro.fim_vigencia
    return registro.inicio_vigencia <= momento and (fim is None or momento <= fim)


def _periodo(registro: Classificacao | Produto) -> str:
    fim = registro.fim_vigencia
    return f"de {registro.inicio_vigencia} {f'até {fim}' if fim else 'em diante'}"


def procedencia() -> list[dict[str, str]]:
    return list(_dados()["fontes"])


def classificacoes(quando: date) -> tuple[Classificacao, ...]:
    return tuple(c for c in _classificacoes().values() if _vigente(c, quando))


def classificacao(codigo: str, quando: date) -> Classificacao | None:
    achada = _classificacoes().get(codigo)
    return achada if achada is not None and _vigente(achada, quando) else None


def produtos(quando: date) -> tuple[Produto, ...]:
    return tuple(p for p in _produtos() if _vigente(p, quando))


def por_ncm(ncm: str, quando: date) -> tuple[Produto, ...]:
    """As linhas do NCM vigentes na data: a do código e a de cada EX da TIPI."""
    return tuple(p for p in produtos(quando) if p.ncm == ncm)


def produto(ncm: str, ex_tipi: str | None, quando: date) -> Produto | None:
    return next((p for p in por_ncm(ncm, quando) if p.ex_tipi == ex_tipi), None)


def aviso_da_incidencia(quando: date) -> str | None:
    """O que a resposta tem de avisar na data: antes da incidência, que ainda não se destaca; de 2028 em diante, que as
    alíquotas da tabela são as de 2027 e podem ter mudado."""
    if quando >= ALIQUOTAS_DA_LEI_NOVA:
        return (
            "as alíquotas de 2028 em diante vêm de lei própria, prevista na Lei 15.588/2026, art. 31; as desta tabela só "
            "valem até ela produzir efeitos (art. 40, parágrafo único): confira se já foi publicada"
        )
    if incidencia.ha_incidencia(quando):
        return None
    return (
        f"o Imposto Seletivo só incide e só se destaca a partir de {incidencia.inicio_por_extenso()} "
        f"({incidencia.DOCUMENTO}); a tabela vale desde 02/02/2027 (Lei 15.588/2026, art. 40, III)"
    )


def _motivos_da_classificacao(
    achada: Classificacao, cst: str, modelo: str | None, quando: date
) -> list[Motivo]:
    motivos = []
    if not _vigente(achada, quando):
        motivos.append(
            Motivo(
                "CCLASSTRIBIS_FORA_DA_VIGENCIA",
                "cClassTribIS",
                f"{achada.codigo} vale {_periodo(achada)}; a data é {quando.isoformat()}",
            )
        )
    if cst != achada.cst:
        motivos.append(
            Motivo("CST_IS_DIVERGENTE", "CSTIS", f"{achada.codigo} é do CST-IS {achada.cst}")
        )
    if modelo is not None and modelo not in achada.documentos:
        permitidos = ", ".join(sorted(achada.documentos))
        motivos.append(
            Motivo(
                "CCLASSTRIBIS_NAO_PERMITIDO_NO_DOCUMENTO",
                "cClassTribIS",
                f"{achada.codigo} é permitido em: {permitidos}",
            )
        )
    return motivos


def _motivo_do_produto(ncm: str, ex_tipi: str | None, quando: date) -> Motivo | None:
    do_ncm = [p for p in _produtos() if p.ncm == ncm]
    if not do_ncm:
        return Motivo(
            "NCM_FORA_DA_TABELA_DO_IS",
            "NCM",
            f"{ncm} não está na tabela de NCM do Imposto Seletivo",
        )
    linha = next((p for p in do_ncm if p.ex_tipi == ex_tipi), None)
    if linha is None:
        conhecidos = ", ".join(p.ex_tipi or "sem EX" for p in do_ncm)
        return Motivo(
            "EX_TIPI_FORA_DA_TABELA_DO_IS",
            "EXTIPI",
            f"o NCM {ncm} está na tabela com: {conhecidos}",
        )
    if not _vigente(linha, quando):
        return Motivo(
            "NCM_FORA_DA_VIGENCIA",
            "NCM",
            f"{ncm} vale {_periodo(linha)}; a data é {quando.isoformat()}",
        )
    return None


def conferir(
    *,
    cst: str,
    classificacao: str,
    ncm: str | None,
    ex_tipi: str | None,
    quando: date,
    modelo: str | None = None,
) -> tuple[Motivo, ...]:
    """O que as tabelas recusam na combinação, na data do fato gerador; vazia quando nada.

    O NCM só tem de estar na tabela de produtos quando o CST tributa: exportação, isenção e suspensão valem para qualquer
    bem. Sem `ncm`, ele não é conferido.
    """
    achada = _classificacoes().get(classificacao)
    if achada is None:
        return (
            Motivo(
                "CCLASSTRIBIS_INEXISTENTE",
                "cClassTribIS",
                f"{classificacao} não está na tabela do Imposto Seletivo",
            ),
        )
    motivos = _motivos_da_classificacao(achada, cst, modelo, quando)
    if ncm is None:
        return tuple(motivos)
    if achada.ncms is not None and not ncm.startswith(achada.ncms):
        aplicaveis = ", ".join(achada.ncms) or "nenhum NCM"
        motivos.append(
            Motivo(
                "NCM_NAO_APLICAVEL_A_CLASSIFICACAO",
                "NCM",
                f"{achada.codigo} se aplica a: {aplicaveis}",
            )
        )
    elif achada.cst in CST_TRIBUTADO and (motivo := _motivo_do_produto(ncm, ex_tipi, quando)):
        motivos.append(motivo)
    return tuple(motivos)


__all__ = [
    "Classificacao",
    "Motivo",
    "Produto",
    "aviso_da_incidencia",
    "classificacao",
    "classificacoes",
    "conferir",
    "por_ncm",
    "procedencia",
    "produto",
    "produtos",
]
