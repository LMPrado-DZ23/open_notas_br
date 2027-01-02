"""Cursor opaco de listagem ordenada por `(created_at, id)`: estável quando uma linha sai entre duas páginas."""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime


def codificar(created_at: datetime, identificador: uuid.UUID) -> str:
    bruto = f"{created_at.isoformat()}|{identificador}".encode()
    return base64.urlsafe_b64encode(bruto).decode()


def decodificar(cursor: str) -> tuple[datetime, uuid.UUID]:
    """`ValueError` quando o cursor não é um que `codificar` emitiria."""
    try:
        criado, identificador = base64.urlsafe_b64decode(cursor.encode()).decode().split("|", 1)
        momento = datetime.fromisoformat(criado)
        # O cursor emitido aqui sempre tem fuso (`created_at` é timestamptz). Sem fuso, ou fora da faixa que o
        # banco aceita em UTC (`0001-01-01T00:00+14:00`), ele é forjado: o asyncpg estourava e a rota dava 500.
        if momento.tzinfo is None:
            raise ValueError("cursor sem fuso horário")
        return momento.astimezone(UTC), uuid.UUID(identificador)
    except (ValueError, OverflowError) as exc:
        raise ValueError("cursor inválido") from exc
