"""Última migration da cadeia do Alembic, para os geradores de documentação.

O número do arquivo não diz a ordem: lotes paralelos entram fora da sequência (a 0064 vem depois da 0075).
"""

from __future__ import annotations

import pathlib

from alembic.script import ScriptDirectory


def ultima(raiz: pathlib.Path) -> str:
    """Revisão que nenhuma outra aponta; o Alembic levanta erro se houver mais de uma."""
    cabeca = ScriptDirectory(str(raiz / "alembic")).get_current_head()
    assert cabeca is not None  # quem chama já conferiu que há migrations
    return cabeca


__all__ = ["ultima"]
