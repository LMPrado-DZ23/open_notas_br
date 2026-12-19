"""Gera `docs/MCP-CONTRATO.json`: o contrato versionado do servidor MCP (ferramentas, escopos, esquemas, respostas).

Sai do código e do OpenAPI vivo (`app.mcp.contrato`); o `--check` reprova o gate quando o arquivo diverge.

Uso::

    python -m scripts.gerar_contrato_mcp          # grava docs/MCP-CONTRATO.json
    python -m scripts.gerar_contrato_mcp --check  # falha se o arquivo estiver defasado
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.main import criar_app
from app.mcp.contrato import contrato

RAIZ = Path(__file__).resolve().parent.parent
DESTINO = "docs/MCP-CONTRATO.json"


def texto() -> str:
    return json.dumps(contrato(criar_app().openapi()), ensure_ascii=False, indent=2) + "\n"


def principal(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--check", action="store_true", help="falha se o arquivo divergir do código"
    )
    args = parser.parse_args(argv)
    destino, conteudo = RAIZ / DESTINO, texto()
    if not args.check:
        destino.write_text(conteudo, encoding="utf-8", newline="\n")
        return 0
    if (
        not destino.is_file()
        or destino.read_text(encoding="utf-8").replace("\r\n", "\n") != conteudo
    ):
        print(f"defasado: {DESTINO}; rode python -m scripts.gerar_contrato_mcp", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(principal(sys.argv[1:]))
