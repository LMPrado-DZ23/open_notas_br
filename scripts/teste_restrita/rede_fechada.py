"""Rede fechada de verdade: enquanto dura o ensaio, o processo não cria socket, não resolve nome nem abre programa.

A trava é um gancho de auditoria do Python (`sys.addaudithook`), que o interpretador consulta dentro da própria criação
do socket: vale para qualquer biblioteca e não há como contornar trocando a função de conexão.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

#: Eventos de https://docs.python.org/3/library/audit_events.html que levam o processo para fora dele.
EVENTOS = frozenset(
    {
        "socket.__new__",
        "socket.connect",
        "socket.sendto",
        "socket.sendmsg",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.gethostbyaddr",
        "socket.getnameinfo",
        "subprocess.Popen",
        "os.system",
        "os.exec",
        "os.posix_spawn",
        "os.spawn",
        "os.startfile",
        "_winapi.CreateProcess",
    }
)


class RedeFechada(RuntimeError):
    """Algo tentou sair do processo durante o ensaio."""


@dataclass(slots=True)
class _Estado:
    fechada: bool = False
    instalada: bool = False
    tentativas: list[str] = field(default_factory=list)


_trava = _Estado()


def _gancho(evento: str, _argumentos: tuple[Any, ...]) -> None:
    if _trava.fechada and evento in EVENTOS:
        _trava.tentativas.append(evento)
        raise RedeFechada(f"o ensaio não sai deste computador ({evento})")


@contextmanager
def rede_fechada() -> Iterator[None]:
    """Fecha a rede no bloco. Tentativa engolida por quem a fez ainda reprova, na saída do bloco."""
    if not _trava.instalada:
        sys.addaudithook(_gancho)
        _trava.instalada = True
    _trava.tentativas = []
    _trava.fechada = True
    try:
        yield
    finally:
        _trava.fechada = False
    if _trava.tentativas:
        raise RedeFechada(f"o ensaio não sai deste computador ({_trava.tentativas[0]})")
