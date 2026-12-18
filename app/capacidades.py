"""Estado de cada operação fiscal por documento, lido de `data/capacidades.json` (V7 §10.4).

O arquivo é a matriz de capacidades (`scripts/matriz.py`) em forma de dado de runtime, gerado por
`scripts/gerar_capacidades.py`; o gate reprova quando ele diverge da matriz. Este módulo só classifica o que a
matriz já diz, sem lista própria de operações.
"""

from __future__ import annotations

import json
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

ARQUIVO: Final = Path(__file__).resolve().parent.parent / "data" / "capacidades.json"
#: Modelos cujo autorizador é uma SEFAZ com serviços em `webservices_sefaz`.
MODELOS_SEFAZ: Final = ("55", "65", "57", "67", "58", "62", "63", "66", "75", "76")
ESTADOS: Final = (
    "implementado",
    "dependencia_externa",
    "nao_aplicavel",
    "em_andamento",
    "nao_iniciado",
)


@lru_cache(maxsize=1)
def _dados() -> dict[str, Any]:
    dados: dict[str, Any] = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    return dados


def fonte() -> str:
    """De onde o arquivo foi gerado, como ele mesmo declara."""
    return str(_dados()["fonte"])


def estado_de(implementacao: str, dependencia: str) -> str:
    """Estado público da operação: o que o motor oferece, o que espera de fora, o que não se aplica."""
    if implementacao == "NOT_APPLICABLE":
        return "nao_aplicavel"
    if implementacao == "IMPLEMENTED":
        return "implementado"
    if dependencia != "NONE":
        return "dependencia_externa"
    if implementacao == "NOT_STARTED":
        return "nao_iniciado"
    return "em_andamento"


def modelos() -> tuple[str, ...]:
    return tuple(_dados()["documentos"])


def documento(modelo: str) -> dict[str, Any]:
    """Nome, operações (com `estado`) e contagem por estado do modelo."""
    bruto = _dados()["documentos"][modelo]
    operacoes = [
        {**operacao, "estado": estado_de(operacao["implementacao"], operacao["dependencia"])}
        for operacao in bruto["operacoes"]
    ]
    contagem = Counter(operacao["estado"] for operacao in operacoes)
    return {
        "modelo": modelo,
        "nome": bruto["nome"],
        "operacoes": operacoes,
        "resumo": {estado: contagem.get(estado, 0) for estado in ESTADOS},
    }
