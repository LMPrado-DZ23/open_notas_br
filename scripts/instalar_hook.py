"""Instala o hook `pre-commit` que roda as mesmas checagens do CI.

O hook vive em `.git/hooks/`, que **não** é versionado. Este script existe para que outro
desenvolvedor (ou outra máquina) reproduza o gate com um comando, em vez de descobrir pelo
CI vermelho.

Uso: python -m scripts.instalar_hook
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

CONTEUDO = """#!/bin/sh
# Gerado por scripts/instalar_hook.py — roda o mesmo que o CI roda.
#
# Se uv estiver disponível, roda o gate num ambiente isolado com os extras do CI. Isso evita que
# dependências extras ou inconsistentes da venv local alterem a análise estática e os testes.
if command -v uv >/dev/null 2>&1; then
    exec uv run --isolated --extra app --extra dev python -m scripts.check_ci
fi
# Fallback para instalações sem uv: usa a venv do projeto quando existir.
if [ -x .venv/Scripts/python.exe ]; then
    PY=.venv/Scripts/python.exe
elif [ -x .venv/bin/python ]; then
    PY=.venv/bin/python
else
    PY=python
fi
exec "$PY" -m scripts.check_ci
"""


def raiz_do_repo() -> Path:
    saida = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(saida.stdout.strip())


def diretorio_hooks() -> Path:
    saida = subprocess.run(
        ["git", "rev-parse", "--git-path", "hooks"],
        capture_output=True,
        text=True,
        check=True,
    )
    caminho = Path(saida.stdout.strip())
    return caminho if caminho.is_absolute() else raiz_do_repo() / caminho


def main() -> int:
    destino = diretorio_hooks() / "pre-commit"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(CONTEUDO, encoding="utf-8")
    modo = destino.stat().st_mode
    destino.chmod(modo | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"hook instalado em {destino}")
    print("Para pular uma vez: git commit --no-verify")
    return 0


if __name__ == "__main__":
    if os.name == "nt":
        print("Windows: o hook roda via Git Bash; se falhar, use `python -m scripts.check_ci`.")
    sys.exit(main())
