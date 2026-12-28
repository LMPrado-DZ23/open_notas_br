"""Tabelas do Portal da NF-e que as regras do MOC citam: prefixo GS1 (882 e 884) e uTrib do comércio exterior (817).

Os dados saem de `scripts/extrair_tabelas_nfe.py`, que diz a origem de cada um.
"""

from __future__ import annotations

import gzip
import json
from datetime import date
from functools import lru_cache
from pathlib import Path

DADOS = Path(__file__).parent / "data"


@lru_cache(maxsize=1)
def _faixas() -> tuple[tuple[int, int], ...]:
    dados = json.loads((DADOS / "gs1_prefixos.json").read_text(encoding="utf-8"))
    return tuple((inicio, fim) for inicio, fim, *_ in dados["faixas"])


@lru_cache(maxsize=1)
def _unidades() -> dict[str, tuple[str, date, date | None]]:
    dados = json.loads(gzip.decompress((DADOS / "ncm_utrib.json.gz").read_bytes()))
    return {
        ncm: (unidade, date.fromisoformat(inicio), date.fromisoformat(fim) if fim else None)
        for ncm, (unidade, inicio, fim) in dados["utrib"].items()
    }


def prefixo_gs1_valido(gtin: str) -> bool:
    """Aba "Valida GTIN": em 14 posições, o prefixo é a 7ª a 9ª no GTIN-8 (seis zeros à frente) e a 2ª a 4ª nos outros; o
    GTIN-14 não começa com zero. Faixa especial (circulação restrita, ISBN, cupom) é válida."""
    if len(gtin) == 14 and gtin[0] == "0":
        return False
    normalizado = gtin.zfill(14)
    prefixo = int(normalizado[6:9] if normalizado.startswith("000000") else normalizado[1:4])
    return any(inicio <= prefixo <= fim for inicio, fim in _faixas())


def unidade_do_comercio_exterior(ncm: str, quando: date) -> str | None:
    """Abreviatura da uTrib do NCM; `None` se ele não está na tabela ou não vigora em `quando`."""
    unidade, inicio, fim = _unidades().get(ncm, (None, date.max, None))
    return unidade if inicio <= quando and (fim is None or quando <= fim) else None


__all__ = ["prefixo_gs1_valido", "unidade_do_comercio_exterior"]
