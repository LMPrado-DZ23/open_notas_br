"""Vigência de teste na tabela de CFOP: a fonte atual não traz fim de vigência em nenhum código."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from app.tax import cfop


def por_vigencia(monkeypatch, codigo: str, inicio: date | None, fim: date | None) -> None:
    dados, indice = cfop._tabela()
    trocado = {**indice, codigo: replace(indice[codigo], inicio=inicio, fim=fim)}
    monkeypatch.setattr(cfop, "_tabela", lambda: (dados, trocado))
