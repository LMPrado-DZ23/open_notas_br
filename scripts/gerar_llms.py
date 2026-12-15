"""Gera `llms.txt` e `docs/API.md` do OpenAPI vivo (V7 §10.7).

São os mesmos textos que `GET /llms.txt` e `GET /api.md` servem (`app.documentacao`); o arquivo versionado
existe para quem lê o repositório sem subir a API, e o `--check` reprova o gate quando ele diverge da API.

Uso::

    python -m scripts.gerar_llms          # grava llms.txt e docs/API.md
    python -m scripts.gerar_llms --check  # falha se algum estiver defasado
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app import documentacao
from app.main import criar_app

RAIZ = Path(__file__).resolve().parent.parent
SAIDAS = {"llms.txt": documentacao.llms_txt, "docs/API.md": documentacao.markdown_da_api}


def principal(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--check", action="store_true", help="falha se algum arquivo divergir da API"
    )
    args = parser.parse_args(argv)
    esquema = criar_app().openapi()
    defasados = []
    for nome, gerar in SAIDAS.items():
        destino, conteudo = RAIZ / nome, gerar(esquema)
        if not args.check:
            destino.write_text(conteudo, encoding="utf-8", newline="\n")
        elif (
            not destino.is_file()
            or destino.read_text(encoding="utf-8").replace("\r\n", "\n") != conteudo
        ):
            defasados.append(nome)
    if defasados:
        print(
            f"defasados: {', '.join(defasados)}; rode python -m scripts.gerar_llms", file=sys.stderr
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(principal(sys.argv[1:]))
