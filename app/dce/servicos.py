"""Endereços do autorizador da DC-e, da página oficial (`data/dce_servicos.json`).

A página publica um único "Ambiente Nacional da DCe" (hosts da SEFAZ-PR), sem divisão por UF: por isso o endereço
não fica no catálogo `webservices_sefaz`, que é por UF (ADR 0030, item 5). O JSON sai de
`scripts.extrair_servicos_dce` (com `--check`), que confere o sha256 da página antes de ler.

`url_chave` (o `urlChave` do `infDCeSupl`) não é publicado: é o endereço de consulta da linha QRCode da página, a
mesma consulta pública da chave (Visão Geral §6.1) — pendência registrada no manifesto.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parent.parent.parent
ARQUIVO = RAIZ / "data" / "dce_servicos.json"
AUTORIZACAO = "DCeAutorizacao"
CONSULTA = "DCeConsulta"
EVENTO = "DCeRecepcaoEvento"
STATUS = "DCeStatusServico"


@cache
def _dados() -> dict[str, Any]:
    return json.loads(ARQUIVO.read_text(encoding="utf-8"))


def url(servico: str, *, tp_amb: str) -> str:
    """Endereço do serviço no ambiente (`tpAmb` "1" produção, "2" homologação)."""
    return str(_dados()["ambientes"][tp_amb]["servicos"][servico])


def url_qrcode(tp_amb: str) -> str:
    return str(_dados()["ambientes"][tp_amb]["qrcode"])


def url_chave(tp_amb: str) -> str:
    return url_qrcode(tp_amb)


def autorizador() -> str:
    return str(_dados()["autorizador"])


__all__ = [
    "ARQUIVO",
    "AUTORIZACAO",
    "CONSULTA",
    "EVENTO",
    "STATUS",
    "autorizador",
    "url",
    "url_chave",
    "url_qrcode",
]
