from __future__ import annotations

import json
from pathlib import Path

from scripts.check_cnae_manifest import verificar


def test_manifesto_da_tabela_cnae_ibge_confere() -> None:
    quantidade, sha256 = verificar()
    assert quantidade == 1332
    assert len(sha256) == 64


def test_manifesto_identifica_a_versao_oficial_das_subclasses() -> None:
    manifesto = json.loads(
        (Path(__file__).resolve().parents[1] / "data/cnae_manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifesto["classificacao"] == "CNAE-Subclasses 2.3"
