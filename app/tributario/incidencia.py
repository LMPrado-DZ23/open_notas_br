"""Data de início da incidência da CBS, do IBS e do Imposto Seletivo: a fonte única do motor.

A LC 214/2025 previa 01/01/2027. O comunicado conjunto da Receita Federal e do Comitê Gestor do IBS de 23/12/2026, que
cumpre acordo judicial homologado no STF com eficácia imediata, fixou "1º de março de 2027" (item 1). Até 28/02/2027
seguem PIS/Cofins, IPI e IOF-Seguros no regime atual (item 2), e o destaque de CBS e IBS nos documentos "continuará como
teste até 28/02/2027, sem incidência ou recolhimento" (item 3.2).

Se a data mudar de novo, troque `INICIO_DA_INCIDENCIA` e a fonte: todo o cálculo lê daqui, na hora da chamada. Importe o
módulo, não a constante; `tests/test_adiamento_incidencia.py` prova que os pontos acompanham.

As regras de validação dos autorizadores (notas técnicas) só leem esta data depois do ajuste anunciado no item 5 do
comunicado. A da NF-e e da NFC-e já foi ajustada (NT 2025.002-RTC v1.62) e a lê por `app.nfe.vigencias.em_teste`; as outras
seguem o texto publicado (docs/DECISOES.md, "Adiamento da incidência da CBS, do IBS e do IS para 1º/03/2027").
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Final

#: Primeiro fato gerador (data de Brasília) e primeira competência com CBS, IBS e IS devidos.
INICIO_DA_INCIDENCIA: date = date(2027, 3, 1)
#: Início que a lei previa. Entre ele e `INICIO_DA_INCIDENCIA` vale a transição.
INICIO_PREVISTO_NA_LEI: Final = date(2027, 1, 1)

DOCUMENTO: Final = (
    "Comunicado conjunto RFB/CGIBS de 23/12/2026 (adiamento da Reforma Tributária do Consumo)"
)
ARQUIVO: Final = (
    "sources/oficiais/adiamento-rtc-2026-12-24/comunicado-conjunto-cgibs-rfb-2026-12-23.html"
)
SHA256: Final = "83399ec5087a1b5d95fb35420af926aca05006feca1ae00da4349be9df341722"

#: Alíquotas (%) que o comunicado manda destacar "a partir de 01/01/2027": CBS por ano. A do IBS (0,1%) é a soma do art.
#: 344 da LC 214/2025. O comunicado não cita o ato que fixou a da CBS nem fala de 2028; o ato é o `ATO_DA_CBS`.
CBS_PUBLICADA: Final[dict[int, Decimal]] = {2027: Decimal("10.4")}
#: `sources/oficiais/nfe-2027-2026-12-22/resolucao-senado-61-2026.pdf`; o cálculo está em `reforma.cbs_fixada_por_ato`.
ATO_DA_CBS: Final[dict[int, str]] = {
    2027: "Resolução do Senado Federal 61/2026, art. 1º (referência de 10,5%), menos 0,1 ponto (LC 214/2025, art. 347)"
}


def ha_incidencia(data: date) -> bool:
    """CBS, IBS e IS são devidos no fato gerador (ou na competência, pelo dia 1º)."""
    return data >= INICIO_DA_INCIDENCIA


def em_transicao(data: date) -> bool:
    """Entre o início previsto na lei e o adiado: destaque de teste, nada de CBS, IBS e IS a recolher."""
    return INICIO_PREVISTO_NA_LEI <= data < INICIO_DA_INCIDENCIA


def aviso_da_aliquota(ano: int) -> str | None:
    """Origem da CBS que o motor usa quando o contribuinte não informa a dele."""
    if ano not in CBS_PUBLICADA:
        return None
    percentual = f"{CBS_PUBLICADA[ano]}".replace(".", ",")
    return f"CBS de {percentual}% em {ano}: {ATO_DA_CBS[ano]}; é também o número do {DOCUMENTO}"


def inicio_por_extenso() -> str:
    return f"{INICIO_DA_INCIDENCIA:%d/%m/%Y}"


__all__ = [
    "ARQUIVO",
    "ATO_DA_CBS",
    "CBS_PUBLICADA",
    "DOCUMENTO",
    "INICIO_DA_INCIDENCIA",
    "INICIO_PREVISTO_NA_LEI",
    "SHA256",
    "aviso_da_aliquota",
    "em_transicao",
    "ha_incidencia",
    "inicio_por_extenso",
]
