"""Regras da NF-e (55) e da NFC-e (65) que mudam na virada para 2027, com a data e a fonte de cada uma.

Uma tabela só: quem aplica a regra pergunta `VIGENCIA.vale_em(data)` e nunca compara o ano por conta própria. A data é a
da emissão (`dhEmi`) **em Brasília**: `2027-01-01T02:30:00Z` ainda é 31/12/2026. Diferente das etapas da NT 2025.002
(`app.contrato_v2.regras_rtc.Etapa`), a data não muda com o ambiente: é o ano do fato, não o cronograma da SEFAZ.

`ITEM_SOMA_IBS_CBS_IS` e `PIS_COFINS_DISPENSADOS` têm a data escrita na norma. As outras duas são a data em que **o motor**
passa a conferir uma regra que já está em produção: a nota de 2026 continua com a conferência que tinha.

O fim do período de teste do IBS e da CBS (`em_teste`) não tem data aqui: é o de `app.tributario.incidencia`, que a NT
2025.002-RTC v1.62 adotou. Este é o único módulo das notas técnicas que lê aquela data.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.tributario import incidencia

VIRADA = date(2027, 1, 1)


@dataclass(frozen=True, slots=True)
class Vigencia:
    desde: date
    fonte: str

    def vale_em(self, emissao: date) -> bool:
        return emissao >= self.desde


def em_teste(emissao: date) -> bool:
    """Até 28/02/2027 a NF-e e a NFC-e aceitam as alíquotas de 2026 e as de 2027 (NT 2025.002-RTC v1.62, p. 7, Obs. 1;
    UB18-10 e UB37-10, exceção 4; UB56-20, exceção 7). No dia seguinte começam a soma da compra da União (UB56-20,
    exceção 6) e, em produção, a CBS monofásica só ad rem (UB95a-20 e UB100-10)."""
    return not incidencia.ha_incidencia(emissao)


ITEM_SOMA_IBS_CBS_IS = Vigencia(
    VIRADA,
    'NT 2026.008 v1.02, item 1 e VB01-10, exceção 1: "Em 2025 e 2026 não somar vIBS, vCBS, vIS, vTotIBSMonoItem, '
    'vTotCBSMonoItem" (F-NFE-NT-2026-008-V1-02)',
)
PIS_COFINS_DISPENSADOS = Vigencia(
    VIRADA,
    "NT 2025.002-RTC v1.62, Q01-20 (745) e S01-20 (748), exceção 2; LC 214/2025, art. 542 "
    "(F-DFE-20261223-NFE-NT-2025-002-V1-62-RTC-NF-E-IBS-CBS-IS-261223-1900). Dispensa só os grupos na nota: PIS e Cofins seguem devidos até 28/02/2027, com as "
    "mesmas obrigações (comunicado conjunto RFB/CGIBS de 23/12/2026, item 2)",
)
CONTA_DO_IBS_E_DA_CBS = Vigencia(
    VIRADA,
    "NT 2025.002-RTC v1.62, UB35-10 (1041), UB54-10 (1052), UB54a-10 (1150) e UB67-10 (1069) "
    "(F-DFE-20261223-NFE-NT-2025-002-V1-62-RTC-NF-E-IBS-CBS-IS-261223-1900); já em produção, conferida pelo motor desde 2027",
)
IBSCBS_PELO_REGIME = Vigencia(
    VIRADA,
    "NT 2026.005 v1.01, itens 2.2 e 2.3 (F-MT3-NT-2026-005-V1.01); em produção desde 14/12/2026, conferida pelo motor "
    "desde 2027",
)

__all__ = [
    "CONTA_DO_IBS_E_DA_CBS",
    "IBSCBS_PELO_REGIME",
    "ITEM_SOMA_IBS_CBS_IS",
    "PIS_COFINS_DISPENSADOS",
    "VIRADA",
    "Vigencia",
    "em_teste",
]
