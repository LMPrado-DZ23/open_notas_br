"""Contratos da administração de serviços. A chave em claro só aparece em `ChaveDeServicoEmitidaOut`."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.contrato_v2.tipos import Estrito

#: Adoção de uma vez: o bastante para o cadastro de hoje, e uma transação curta.
MAXIMO_DE_ADOCOES = 200


class ChaveDeServicoIn(Estrito):
    dias_validade: int | None = Field(
        ..., ge=1, le=3650, description="Obrigatório; `null` = sem prazo"
    )


class ServicoIn(ChaveDeServicoIn):
    nome: str = Field(..., min_length=2, max_length=120, examples=["painel"])


class ChaveDeServicoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    prefixo: str
    expira_em: datetime | None
    revogada_em: datetime | None
    created_at: datetime


class ChaveDeServicoEmitidaOut(ChaveDeServicoOut):
    chave: str = Field(
        description="Chave em claro (`X-Admin-Key`). Guarde agora: o servidor guarda só o hash e não a exibe de novo."
    )


class ServicoCriadoOut(BaseModel):
    id: uuid.UUID
    nome: str
    created_at: datetime
    chave: ChaveDeServicoEmitidaOut


class ServicoOut(BaseModel):
    id: uuid.UUID
    nome: str
    created_at: datetime
    consumidores: int = Field(description="Quantos consumidores o serviço administra")
    chaves: list[ChaveDeServicoOut]


class AdocaoIn(Estrito):
    consumidor_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=MAXIMO_DE_ADOCOES)


class AdocaoOut(BaseModel):
    servico_id: uuid.UUID
    adotados: list[uuid.UUID]
    ja_eram: list[uuid.UUID]


class ConsumidorSoltoOut(BaseModel):
    servico_id: uuid.UUID
    consumidor_id: uuid.UUID


__all__ = [
    "MAXIMO_DE_ADOCOES",
    "AdocaoIn",
    "AdocaoOut",
    "ChaveDeServicoEmitidaOut",
    "ChaveDeServicoIn",
    "ChaveDeServicoOut",
    "ConsumidorSoltoOut",
    "ServicoCriadoOut",
    "ServicoIn",
    "ServicoOut",
]
