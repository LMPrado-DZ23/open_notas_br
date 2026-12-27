"""Alíquota da CBS e redutor de compras governamentais publicados por ano, fora do texto da lei.

A LC 214/2025 delega os dois números ao Senado (arts. 18, 347, 370 e 472). A Resolução do Senado Federal 61/2026 (DOU
11/12/2026; `sources/oficiais/nfe-2027-2026-12-22/`) fixou os de 2027, e o Portal da NF-e os publicou em tabela, que é a que
as notas técnicas mandam consultar (NT 2025.002-RTC v1.61, UB56-20; NT 2026.004 v1.02, §3). `app.tributario.reforma` continua
só com o que está escrito na lei.

Ano sem publicação devolve `None`: nada é estimado. Percentuais em `Decimal` (10.4 = 10,4%).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

RESOLUCAO: Final = "Resolução do Senado Federal 61/2026"


@dataclass(frozen=True, slots=True)
class Publicacao:
    documento: str
    arquivo: str
    sha256: str


TABELA_CBS: Final = Publicacao(
    "Tabela de Alíquotas da CBS (IT 2026.002 v2.00)",
    "sources/oficiais/portal-nfe-2026-12-26/cbs-aliquotas-20261224.xlsx",
    "f27db0f330cb1aff747b52e49a434a7429dc18b3f650b4c1c401b02b4bbc1765",
)
TABELA_REDUTOR: Final = Publicacao(
    "Tabela do redutor de compras governamentais (IT 2026.005 v1.00)",
    "sources/oficiais/portal-nfe-2026-12-26/cbs-redutor-gov-20261224.xlsx",
    "fa085c32eead3827c1b46fb0676a954bffa5d3c43ad393ae2f1fc8007d7bde1e",
)

#: CBS (%) por ano, "a ser informada nos Documentos Fiscais": já com a redução de 0,1 ponto do art. 347.
CBS_PUBLICADA: Final[dict[int, Decimal]] = {2027: Decimal("10.4")}
#: Redutor (%) por ano. A tabela só traz o início; a resolução o fixa "para o exercício de 2027".
_REDUTOR: Final[dict[int, Decimal]] = {2027: Decimal("39.7")}


@dataclass(frozen=True, slots=True)
class Redutor:
    """Redutor do ano para o `pRedutor` do `gCompraGov`."""

    percentual: Decimal
    fundamento: str
    fonte: Publicacao

    @property
    def ppm(self) -> int:
        return int(self.percentual * 10_000)


def _ano(quando: date | int) -> int:
    return quando.year if isinstance(quando, date) else quando


def cbs_publicada(quando: date | int) -> Decimal | None:
    """CBS (%) do ano na tabela oficial; `None` sem publicação."""
    return CBS_PUBLICADA.get(_ano(quando))


def redutor_compra_governamental(quando: date | int) -> Redutor | None:
    """Redutor das compras da administração direta, autarquias e fundações na data; `None` sem publicação."""
    percentual = _REDUTOR.get(_ano(quando))
    if percentual is None:
        return None
    return Redutor(
        percentual,
        f"{RESOLUCAO}, art. 2º, observadas as exceções do parágrafo único do art. 472 da LC 214/2025",
        TABELA_REDUTOR,
    )


def redutor_confere(ppm: int, quando: date | int) -> bool | None:
    """Se o redutor informado é o do ano, ou zero (exceções do art. 472). `None`: ano sem redutor publicado."""
    redutor = redutor_compra_governamental(quando)
    return None if redutor is None else ppm in (0, redutor.ppm)


def aviso_da_aliquota(ano: int) -> str | None:
    """Origem da CBS usada sem alíquota informada, e o que ela não considera."""
    cbs = cbs_publicada(ano)
    if cbs is None:
        return None
    percentual = f"{cbs}".replace(".", ",")
    return (
        f"CBS de {percentual}% em {ano}: {TABELA_CBS.documento}, que aplica a {RESOLUCAO} (10,5%) menos 0,1 ponto "
        "percentual (LC 214/2025, art. 347), sem redução nem redutor"
    )


__all__ = [
    "CBS_PUBLICADA",
    "RESOLUCAO",
    "TABELA_CBS",
    "TABELA_REDUTOR",
    "Publicacao",
    "Redutor",
    "aviso_da_aliquota",
    "cbs_publicada",
    "redutor_compra_governamental",
    "redutor_confere",
]
