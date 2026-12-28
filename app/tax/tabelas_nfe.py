"""Tabelas do Portal da NF-e que as regras citam: prefixo GS1 (882 e 884), uTrib do comércio exterior (817), combustíveis do
ICMS monofásico (NT 2023.001) e códigos de produtos da ANP (761).

Os dados saem de `scripts/extrair_tabelas_nfe.py`, que diz a origem de cada um.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

DADOS = Path(__file__).parent / "data"


@dataclass(frozen=True)
class CombustivelMonofasico:
    """Linha da tabela de combustíveis do ICMS monofásico; `pBio` e `origComb` dizem se a tabela exige o grupo."""

    uTrib: str
    pBio: bool
    origComb: bool
    adRemICMS: Decimal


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


@lru_cache(maxsize=1)
def _combustiveis() -> dict[str, list[tuple[CombustivelMonofasico, date, date]]]:
    dados = json.loads((DADOS / "combustiveis_monofasicos.json").read_text(encoding="utf-8"))
    return {
        codigo: [
            (
                CombustivelMonofasico(
                    item["uTrib"], item["pBio"], item["origComb"], Decimal(aliquota)
                ),
                date.fromisoformat(inicio),
                date.fromisoformat(fim) if fim else date.max,
            )
            for aliquota, inicio, fim in item["aliquotas"]
        ]
        for codigo, item in dados["produtos"].items()
    }


@lru_cache(maxsize=1)
def _produtos_anp() -> frozenset[str]:
    dados = json.loads(gzip.decompress((DADOS / "produtos_anp.json.gz").read_bytes()))
    return frozenset(dados["codigos"])


def prefixo_gs1_valido(gtin: str) -> bool:
    """Aba "Valida GTIN": em 14 posições, o prefixo é a 7ª a 9ª no GTIN-8 (seis zeros à frente) e a 2ª a 4ª nos outros.
    Faixa especial (circulação restrita, ISBN, cupom) é válida."""
    normalizado = gtin.zfill(14)
    prefixo = int(normalizado[6:9] if normalizado.startswith("000000") else normalizado[1:4])
    return any(inicio <= prefixo <= fim for inicio, fim in _faixas())


def unidade_do_comercio_exterior(ncm: str, quando: date) -> str | None:
    """Abreviatura da uTrib do NCM; `None` se ele não está na tabela ou não vigora em `quando`."""
    unidade, inicio, fim = _unidades().get(ncm, (None, date.max, None))
    return unidade if inicio <= quando and (fim is None or quando <= fim) else None


def combustivel_monofasico(codigo: str, quando: date) -> CombustivelMonofasico | None:
    """O produto da ANP com a alíquota que vigora em `quando`; `None` se ele não está sujeito ao ICMS monofásico."""
    vigencias = _combustiveis().get(codigo, [])
    return next((item for item, inicio, fim in vigencias if inicio <= quando <= fim), None)


def produto_anp_existe(codigo: str) -> bool:
    return codigo in _produtos_anp()


__all__ = [
    "CombustivelMonofasico",
    "combustivel_monofasico",
    "prefixo_gs1_valido",
    "produto_anp_existe",
    "unidade_do_comercio_exterior",
]
