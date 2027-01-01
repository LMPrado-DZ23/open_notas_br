"""De onde veio cada credencial `nbc_` e cada chave de empresa: o que a emitiu por último.

Serve ao encerramento (`app.consumidores.encerramento`), que precisa saber o que uma credencial vazada deixou. Nulo = desconhecida:
a de antes de existir o registro. Nunca se presume a origem de quem não a gravou.
"""

from __future__ import annotations

import uuid
from typing import Final

PLATAFORMA: Final = "plataforma"
_CREDENCIAL: Final = "credencial:"
_SERVICO: Final = "servico:"
#: `LIKE` das que um consumidor emitiu com credencial dele.
DE_CREDENCIAL: Final = f"{_CREDENCIAL}%"


def da_credencial(credencial_id: uuid.UUID) -> str:
    return f"{_CREDENCIAL}{credencial_id}"


def do_servico(chave_id: uuid.UUID) -> str:
    return f"{_SERVICO}{chave_id}"


def de_fora(origem: str | None) -> bool:
    """Emitida por quem está acima do consumidor: a plataforma ou uma chave de serviço."""
    return origem is not None and (origem == PLATAFORMA or origem.startswith(_SERVICO))


__all__ = ["DE_CREDENCIAL", "PLATAFORMA", "da_credencial", "de_fora", "do_servico"]
