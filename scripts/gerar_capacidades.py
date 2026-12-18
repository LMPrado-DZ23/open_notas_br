"""Gera `data/capacidades.json`, o que `GET /v1/capacidades` serve, a partir de `scripts/matriz.py`.

A matriz é a única fonte do estado de cada capacidade (V7 §9). A rota não repete a classificação: lê este
arquivo, que é a matriz em forma de dado de runtime, e o gate reprova (`--check`) quando ele diverge dela.

Uso::

    python -m scripts.gerar_capacidades          # grava data/capacidades.json
    python -m scripts.gerar_capacidades --check  # falha se o arquivo estiver defasado
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from scripts.matriz import CELULAS

RAIZ = Path(__file__).resolve().parent.parent
SAIDA = RAIZ / "data" / "capacidades.json"

#: Identificador do modelo na API -> documento da matriz.
DOCUMENTOS: dict[str, str] = {
    "55": "NF-e (55)",
    "65": "NFC-e (65)",
    "57": "CT-e (57)",
    "67": "CT-e OS (67)",
    "58": "MDF-e (58)",
    "62": "NFCom (62)",
    "63": "BP-e (63)",
    "bpe-tm": "BP-e TM (63)",
    "bpe-ta": "BP-e TA (63)",
    "75": "NFAg (75)",
    "76": "NFGás (76)",
    "66": "NF3e (66)",
    "99": "DC-e (99)",
    "nfse-nacional": "NFS-e nacional",
    "nfse-municipal": "NFS-e municipal (ABRASF)",
}


def montar() -> dict[str, Any]:
    documentos: dict[str, Any] = {}
    for modelo, nome in DOCUMENTOS.items():
        documentos[modelo] = {
            "nome": nome,
            "operacoes": [
                {
                    "capacidade": celula.capacidade,
                    "escopo": {k: v for k, v in vars(celula.escopo).items() if v},
                    "implementacao": str(celula.implementacao),
                    "validacao": str(celula.validacao),
                    "dependencia": str(celula.dependencia),
                    "evidencia": celula.evidencia,
                    "fonte": celula.fonte,
                    "nota": celula.nota,
                }
                for celula in CELULAS
                if celula.documento == nome
            ],
        }
    return {
        "gerado_por": "scripts/gerar_capacidades.py",
        "fonte": "scripts/matriz.py (docs/MATRIZ-CAPACIDADES.md)",
        "documentos": documentos,
    }


def principal(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--check", action="store_true", help="falha se data/capacidades.json divergir"
    )
    args = parser.parse_args(argv)
    conteudo = json.dumps(montar(), ensure_ascii=False, indent=2) + "\n"
    if args.check:
        if not SAIDA.is_file() or SAIDA.read_text(encoding="utf-8") != conteudo:
            print(
                "data/capacidades.json defasado: rode python -m scripts.gerar_capacidades",
                file=sys.stderr,
            )
            return 1
        return 0
    SAIDA.write_text(conteudo, encoding="utf-8", newline="\n")
    print(f"{SAIDA.name} gravado")
    return 0


if __name__ == "__main__":
    raise SystemExit(principal(sys.argv[1:]))
