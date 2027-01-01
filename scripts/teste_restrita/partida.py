"""Primeiro passo do comando da pessoa: só a biblioteca padrão, para reconhecer uma instalação incompleta.

Quem chama (`scripts/teste-restrita.cmd`) instala de novo quando o código de saída é `INCOMPLETO`.
"""

from __future__ import annotations

import sys

INCOMPLETO = 86


def main() -> int:
    try:
        if "--enviar" in sys.argv:
            import app.api.v2.nfse  # noqa: F401  # o envio só a importaria depois da confirmação
        from scripts.teste_restrita.__main__ import main as roteiro
    except ImportError:
        return INCOMPLETO
    return roteiro()


if __name__ == "__main__":
    sys.exit(main())
