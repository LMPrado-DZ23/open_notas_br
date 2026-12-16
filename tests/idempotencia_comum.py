"""`Idempotency-Key` das emissões v1 nos testes."""

from __future__ import annotations

import uuid


def com_chave(cabecalho: dict[str, str], chave: str | None = None) -> dict[str, str]:
    """O cabeçalho com a chave dada ou, sem ela, uma nova (cada emissão é um pedido novo)."""
    return {**cabecalho, "Idempotency-Key": chave or uuid.uuid4().hex}
