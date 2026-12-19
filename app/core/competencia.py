"""Competência (ano e mês) aceita nas entradas: só mês do calendário.

`0000-06` e `2026-13` têm a forma certa e não são mês nenhum: passavam pela entrada, iam para o banco e só quebravam
adiante, na conta de vigência. O tipo único recusa na validação do pedido.
"""

from __future__ import annotations

import re
from typing import Annotated, Any

from pydantic import StringConstraints

_PADRAO = r"^20[0-9]{2}-(0[1-9]|1[0-2])$"

#: `AAAA-MM`, de 2000 a 2099.
Competencia = Annotated[str, StringConstraints(pattern=_PADRAO)]
#: `AAAAMM` dos documentos de serviço. O `TCompet` do XSD é `[0-9]{1,6}`, então o mês inválido não seria recusado nele.
AnoMes = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}(0[1-9]|1[0-2])$")]


def competencia_valida(valor: Any) -> bool:
    """O mesmo critério de `Competencia`, para a entrada que não passa por schema (CSV e parceiros)."""
    return isinstance(valor, str) and re.fullmatch(_PADRAO, valor) is not None


__all__ = ["AnoMes", "Competencia", "competencia_valida"]
