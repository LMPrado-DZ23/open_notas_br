"""Peças comuns do simulador do Integra Contador: a recusa e o marcador de documento sintético."""

from __future__ import annotations

import base64
from typing import Any, Final

PDF_SIMULADO: Final = base64.b64encode(
    b"%PDF-1.4\n% documento SIMULADO pelo open_notas_br\n"
).decode()

Mensagens = list[dict[str, str]]
Saida = tuple[Mensagens, Any]


class Recusa(Exception):
    """Resposta de erro do simulador: HTTP, código e texto da página de mensagens do serviço."""

    def __init__(self, status: int, codigo: str, texto: str) -> None:
        super().__init__(texto)
        self.status = status
        self.codigo = codigo
        self.texto = texto


def mensagem(codigo: str, texto: str) -> dict[str, str]:
    return {"codigo": codigo, "texto": texto}


__all__ = ["PDF_SIMULADO", "Mensagens", "Recusa", "Saida", "mensagem"]
