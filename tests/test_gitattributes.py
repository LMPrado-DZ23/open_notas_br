"""`.gitattributes`: a última regra vence, então `* text=auto` vem antes de toda exceção que preserva bytes."""

from __future__ import annotations

from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def test_regra_geral_vem_antes_das_excecoes() -> None:
    linhas = (RAIZ / ".gitattributes").read_text(encoding="utf-8").splitlines()
    regras = [linha for linha in linhas if linha.strip() and not linha.startswith("#")]

    assert regras[0].split() == ["*", "text=auto"], "exceção antes da regra geral não vale no Linux"
