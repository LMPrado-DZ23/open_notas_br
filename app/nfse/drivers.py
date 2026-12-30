"""Resultado normalizado da NFS-e municipal: o que o driver (`app/nfse/abrasf204`) devolve e a rota interpreta."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class CategoriaErro(StrEnum):
    """Espelha o contrato RFC 7807 (§1.4)."""

    SEFAZ = "SEFAZ"
    MUNICIPIO = "MUNICIPIO"
    VALIDACAO = "VALIDACAO"
    INTERNO = "INTERNO"


@dataclass(frozen=True, slots=True)
class ResultadoDriver:
    """Retorno normalizado de qualquer driver. O adaptador não olha o driver."""

    sucesso: bool
    codigo: str | None = None
    mensagem: str | None = None
    xml_enviado: bytes | None = None
    xml_retorno: bytes | None = None
    protocolo: str | None = None
    numero_nfse: str | None = None
    link_nfse: str | None = None
    erro_categoria: CategoriaErro | None = None
    extras: dict[str, Any] = field(default_factory=dict)
