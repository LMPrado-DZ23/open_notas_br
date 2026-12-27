"""Data de início da incidência da CBS, do IBS e do Imposto Seletivo: a fonte única do motor.

A LC 214/2025 previa 01/01/2027. O comunicado conjunto da Receita Federal e do Comitê Gestor do IBS de 23/12/2026, que
cumpre acordo judicial homologado no STF com eficácia imediata, fixou "1º de março de 2027" (item 1). Até 28/02/2027
seguem PIS/Cofins, IPI e IOF-Seguros no regime atual (item 2), e o destaque de CBS e IBS nos documentos "continuará como
teste até 28/02/2027, sem incidência ou recolhimento" (item 3.2).

Se a data mudar de novo, troque `INICIO_DA_INCIDENCIA` e a fonte: todo o cálculo lê daqui, na hora da chamada. Importe o
módulo, não a constante; `tests/test_adiamento_incidencia.py` prova que os pontos acompanham.

As regras de validação dos autorizadores também leem daqui, desde que as notas técnicas de 23/12/2026 as mudaram para
01/03/2027: NT 2025.002-RTC v1.62 da NF-e e da NFC-e (por `app.nfe.vigencias.em_teste`); NT 2027.001 v1.00 de BP-e, CT-e,
NF3e, NFCom, NFAg e NFGás (p. 3, alíquotas da transição e `vTotDFe`; regras 365 e 347) e NT 2026.005 SN v1.02 de NFCom, BP-e
e CT-e (p. 3). Ver docs/DECISOES.md, "Notas técnicas de 23/12/2026".
"""

from __future__ import annotations

from datetime import date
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


def ha_incidencia(data: date) -> bool:
    """CBS, IBS e IS são devidos no fato gerador (ou na competência, pelo dia 1º)."""
    return data >= INICIO_DA_INCIDENCIA


def em_transicao(data: date) -> bool:
    """Entre o início previsto na lei e o adiado: destaque de teste, nada de CBS, IBS e IS a recolher."""
    return INICIO_PREVISTO_NA_LEI <= data < INICIO_DA_INCIDENCIA


def inicio_por_extenso() -> str:
    return f"{INICIO_DA_INCIDENCIA:%d/%m/%Y}"


__all__ = [
    "ARQUIVO",
    "DOCUMENTO",
    "INICIO_DA_INCIDENCIA",
    "INICIO_PREVISTO_NA_LEI",
    "SHA256",
    "em_transicao",
    "ha_incidencia",
    "inicio_por_extenso",
]
