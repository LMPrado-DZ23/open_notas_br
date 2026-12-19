"""A faixa do `signxml` deixa de fora a versão que recusa assinar com SHA-1.

A 5.5.1 (19/12/2026) trocou a recusa que `check_deprecated_methods` liberava por uma que nenhuma subclasse libera. O
leiaute oficial de NF-e, NFC-e, CT-e, MDF-e e ABRASF 2.04 fixa RSA-SHA1: com ela o motor não assina documento nenhum.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement

EXTRAS = tomllib.loads(
    (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
)["project"]["optional-dependencies"]


@pytest.mark.parametrize("extra", ["app", "assinatura"])
def test_a_faixa_do_signxml_nao_alcanca_a_versao_que_recusa_sha1(extra: str) -> None:
    (faixa,) = (
        requisito.specifier
        for requisito in map(Requirement, EXTRAS[extra])
        if requisito.name == "signxml"
    )
    assert "5.5.0" in faixa
    assert "5.5.1" not in faixa
    assert "6.0.0" not in faixa
