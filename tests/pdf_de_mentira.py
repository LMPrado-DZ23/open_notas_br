"""Funções que o processo de `app.danfe.fora_do_laco` importa pelo nome (`tests/test_pdf_fora_do_laco.py`)."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

from lxml import etree


def pid() -> bytes:
    return str(os.getpid()).encode()


def ambiente() -> bytes:
    """O que o filho ainda enxerga do ambiente, fora o que o próprio sistema põe."""
    return " ".join(sorted(os.environ)).encode()


def importados() -> list[str]:
    """O que o filho já importou quando recebe o pedido."""
    return sorted(sys.modules)


def esperar(sinal: str, *_args: Any, **_kwargs: Any) -> bytes:
    """Só devolve depois que o arquivo existe; ao lado dele, avisa que começou."""
    Path(f"{sinal}.comecou").touch()
    while not Path(sinal).exists():
        time.sleep(0.01)
    return b"%PDF-1.4 fim"


def sem_fim() -> bytes:
    while True:
        time.sleep(0.01)


def morrer() -> bytes:
    os._exit(3)


class SoAqui(Exception):
    """Exceção que não se reconstrói do outro lado do cano."""

    def __init__(self, a: str, b: str) -> None:
        super().__init__(a)


def levantar(qual: str) -> bytes:
    if qual == "xml":
        etree.fromstring(b"<aberto")
    raise SoAqui("dado do cliente", "x")
