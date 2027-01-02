"""`lru_cache` com uma cópia por thread."""

from __future__ import annotations

import threading
from collections.abc import Callable
from functools import lru_cache, update_wrapper
from typing import Any


class CachePorThread[R]:
    """Para o que é caro de criar e não pode ser dividido entre threads: o `XMLSchema` guarda o `error_log` no próprio
    objeto, e duas threads validando no mesmo leriam o erro uma da outra.
    """

    def __init__(self, funcao: Callable[..., R], maxsize: int = 64) -> None:
        self._cache = lru_cache(maxsize)(lambda _thread, *args: funcao(*args))
        update_wrapper(self, funcao)

    def __call__(self, *args: Any) -> R:
        return self._cache(threading.get_ident(), *args)

    def cache_clear(self) -> None:
        self._cache.cache_clear()
