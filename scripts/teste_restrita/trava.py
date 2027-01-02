"""Uma execução do envio por vez neste computador.

A trava é do sistema operacional, presa ao arquivo aberto: quando o processo termina, mesmo derrubado, o sistema a solta.
O arquivo que fica não trava nada.
"""

from __future__ import annotations

import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

from scripts.teste_restrita.banco_local import NOME
from scripts.teste_restrita.conversa import Parada

#: Fora da pasta do projeto: o banco do teste é um só no computador, mesmo com duas cópias do projeto.
ARQUIVO = Path(tempfile.gettempdir()) / f"{NOME}.lock"

if sys.platform == "win32":
    import msvcrt

    def _travar(arquivo: IO[bytes]) -> None:
        arquivo.seek(0)
        msvcrt.locking(arquivo.fileno(), msvcrt.LK_NBLCK, 1)

    def _soltar(arquivo: IO[bytes]) -> None:
        arquivo.seek(0)
        msvcrt.locking(arquivo.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _travar(arquivo: IO[bytes]) -> None:
        fcntl.flock(arquivo, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _soltar(arquivo: IO[bytes]) -> None:
        fcntl.flock(arquivo, fcntl.LOCK_UN)


@contextmanager
def execucao_unica() -> Iterator[None]:
    with ARQUIVO.open("ab") as arquivo:
        try:
            _travar(arquivo)
        except OSError as exc:
            raise Parada(
                "o teste já está aberto em outra janela. Termine ou feche aquela antes de começar outra; nada foi enviado "
                "por esta",
                codigo="JA_ABERTO",
            ) from exc
        try:
            yield
        finally:
            _soltar(arquivo)
