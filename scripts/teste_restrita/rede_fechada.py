"""Rede fechada: enquanto dura o ensaio, o Python deste processo não cria socket, não resolve nome nem abre programa.

A trava é um gancho de auditoria do Python (`sys.addaudithook`), que o interpretador consulta dentro da própria criação
do socket: vale para toda biblioteca que usa o `socket` do Python, e trocar a função de conexão não a contorna.

Não cobre o que não passa por esses eventos: biblioteca nativa chamada por `ctypes`, o HTTP próprio da libxml2, arquivo em
pasta de rede (UNC) nem envio por conexão aberta antes do bloco. O ensaio não usa nenhum deles; contra código hostil, a
trava não protege.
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


_RESOLVE_NOME = frozenset({"socket.getaddrinfo", "socket.gethostbyname"})
_SISTEMA_NACIONAL = "nfse.gov.br"
_RESTRITA = f"producaorestrita.{_SISTEMA_NACIONAL}"


class RedeFechada(RuntimeError):
    """Algo tentou sair do processo durante o ensaio."""


@dataclass(slots=True)
class _Estado:
    fechada: bool = False
    sem_producao: bool = False
    instalada: bool = False
    tentativas: list[str] = field(default_factory=list)


_trava = _Estado()


def _gancho(evento: str, argumentos: tuple[Any, ...]) -> None:
    if _trava.sem_producao and evento in _RESOLVE_NOME and _de_producao(argumentos[0]):
        raise RedeFechada("o teste só fala com a Produção Restrita; este endereço é de produção")
    if _trava.fechada and evento in EVENTOS:
        _trava.tentativas.append(evento)
        raise RedeFechada(f"o ensaio não sai deste computador ({evento})")


def _de_producao(host: object) -> bool:
    nome = host.decode("ascii", "replace") if isinstance(host, bytes) else str(host)
    nome = "." + nome.lower().rstrip(".")
    return nome.endswith(f".{_SISTEMA_NACIONAL}") and not nome.endswith(f".{_RESTRITA}")


def _instalar() -> None:
    if not _trava.instalada:
        sys.addaudithook(_gancho)
        _trava.instalada = True


@contextmanager
def sem_producao() -> Iterator[None]:
    """No envio, nenhum endereço de produção do sistema nacional chega a ser resolvido."""
    _instalar()
    _trava.sem_producao = True
    try:
        yield
    finally:
        _trava.sem_producao = False


@contextmanager
def rede_fechada() -> Iterator[None]:
    """Fecha a rede no bloco. Tentativa engolida por quem a fez ainda reprova, na saída do bloco."""
    _instalar()
    _trava.tentativas = []
    _trava.fechada = True
    try:
        yield
    finally:
        _trava.fechada = False
    if _trava.tentativas:
        raise RedeFechada(f"o ensaio não sai deste computador ({_trava.tentativas[0]})")
