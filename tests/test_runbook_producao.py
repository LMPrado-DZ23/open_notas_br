"""Toda rota que o runbook da primeira emissão em produção manda chamar existe no contrato publicado."""

from __future__ import annotations

import json
import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
RUNBOOK = RAIZ / "docs" / "runbooks" / "primeira-emissao-producao.md"
_CHAMADA = re.compile(r"`(GET|POST|PUT|PATCH|DELETE) (/[^`?\s]+)")


def test_toda_rota_citada_existe_com_o_metodo() -> None:
    caminhos = json.loads((RAIZ / "openapi.json").read_text(encoding="utf-8"))["paths"]
    citadas = _CHAMADA.findall(RUNBOOK.read_text(encoding="utf-8"))

    assert len(citadas) > 30, "o padrão parou de achar as rotas"
    faltam = [f"{m} {c}" for m, c in citadas if m.lower() not in caminhos.get(c, {})]
    assert not faltam
    # Rota escrita sem o método escaparia da conferência.
    soltas = re.findall(r"`(/v[12]/[^`]*)`", RUNBOOK.read_text(encoding="utf-8"))
    assert not soltas
