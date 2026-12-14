"""Contratos do multiconsumidor (ADR 0015).

Chave em claro aparece **só** nas respostas de emissão (`ConsumidorCriadoOut`, `CredencialConsumidorEmitidaOut`,
`TenantDoConsumidorCriadoOut`, `VinculoCredencialOut`). Nenhuma saída traz hash, e a visão de tenant para o
consumidor não traz o prefixo da chave do dono.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.consumidores.escopos import ESCOPOS_CONSUMIDOR, EscopoConsumidor, EscopoVinculo
from app.consumidores.service import Relacao
from app.core.ufs import siglas
from notasbr.cadastros import cnpj_valido, normalizar_cnpj

_PADRAO_SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
_PADRAO_RAIZ = re.compile(r"^[0-9A-Z]{8}$")


def _slug(valor: str) -> str:
    normalizado = valor.strip().lower()
    if not _PADRAO_SLUG.match(normalizado):
        raise ValueError(
            "slug deve conter apenas minúsculas, dígitos e hífen, sem começar ou terminar com hífen"
        )
    return normalizado


class ConsumidorCreate(BaseModel):
    """Consumidor novo (operação de plataforma). Sem `escopos`, a primeira credencial recebe todos."""

    slug: str = Field(..., min_length=2, max_length=64, examples=["brizu"])
    nome: str = Field(..., min_length=2, max_length=200, examples=["Brizu"])
    escopos: list[EscopoConsumidor] = Field(default_factory=lambda: list(ESCOPOS_CONSUMIDOR))

    @field_validator("slug")
    @classmethod
    def _validar_slug(cls, valor: str) -> str:
        return _slug(valor)


class ConsumidorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    nome: str
    status: str
    created_at: datetime
    #: Cota própria por minuto (2ª fatia). Nula = padrão da configuração.
    limite_requisicoes_por_minuto: int | None = None


class ConsumidorAjusteIn(BaseModel):
    """Ajuste de plataforma: suspender/reativar e definir a cota. Campo ausente não muda; `null` na cota volta ao
    padrão da configuração. Suspender desliga a credencial do consumidor **e** as chaves dos tenants dele."""

    status: Literal["ativo", "suspenso"] | None = None
    limite_requisicoes_por_minuto: int | None = Field(default=None, ge=1, le=1_000_000)


class CredencialConsumidorIn(BaseModel):
    """Credencial adicional. `escopos` vazio é aceito e nega tudo — ausência não vira acesso amplo."""

    nome: str = Field(..., min_length=1, max_length=120)
    escopos: list[EscopoConsumidor]
    dias_validade: int | None = Field(default=None, ge=1, le=3650)


class CredencialConsumidorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    nome: str
    prefixo: str
    escopos: list[str]
    expira_em: datetime | None = None
    revogada_em: datetime | None = None
    created_at: datetime


class CredencialConsumidorEmitidaOut(CredencialConsumidorOut):
    chave: str = Field(
        ...,
        description="Chave em claro. Guarde agora: o servidor guarda só o hash e não a exibe de novo.",
    )


class ConsumidorCriadoOut(ConsumidorOut):
    credencial: CredencialConsumidorEmitidaOut


class TenantDoConsumidorOut(BaseModel):
    """O tenant como o consumidor o enxerga: `relacao` diz se ele é dono ou vinculado."""

    id: uuid.UUID
    slug: str
    nome: str
    status: str
    relacao: Relacao
    created_at: datetime


class TenantDoConsumidorCriadoOut(TenantDoConsumidorOut):
    api_key: str = Field(..., description="Chave do tenant, em claro, exibida uma única vez.")
    webhook_secret: str | None = None


class EmpresaIn(BaseModel):
    """Empresa pelo CNPJ raiz (8 posições; alfanumérico a partir de julho/2026)."""

    cnpj_raiz: str = Field(..., min_length=8, max_length=10, examples=["11222333"])
    nome: str = Field(..., min_length=2, max_length=200)

    @field_validator("cnpj_raiz")
    @classmethod
    def _raiz(cls, valor: str) -> str:
        normalizado = normalizar_cnpj(valor)
        if not _PADRAO_RAIZ.match(normalizado):
            raise ValueError("cnpj_raiz deve ter 8 posições (dígitos ou letras maiúsculas)")
        return normalizado


class EmpresaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    cnpj_raiz: str
    nome: str
    created_at: datetime


class EstabelecimentoIn(BaseModel):
    cnpj: str = Field(..., min_length=14, max_length=18, examples=["11222333000181"])
    nome: str | None = Field(default=None, max_length=200)
    uf: str | None = Field(default=None, min_length=2, max_length=2)

    @field_validator("cnpj")
    @classmethod
    def _cnpj(cls, valor: str) -> str:
        if not cnpj_valido(valor):
            raise ValueError("cnpj inválido (dígito verificador)")
        return normalizar_cnpj(valor)

    @field_validator("uf")
    @classmethod
    def _uf(cls, valor: str | None) -> str | None:
        if valor is None:
            return None
        if valor.upper() not in siglas():
            raise ValueError("uf desconhecida")
        return valor.upper()


class EstabelecimentoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    empresa_id: uuid.UUID
    cnpj: str
    nome: str | None = None
    uf: str | None = None
    created_at: datetime


class VinculoIn(BaseModel):
    """O tenant autoriza outro consumidor. `escopos` precisa de pelo menos um: vínculo sem escopo não serve."""

    consumidor: str = Field(..., min_length=2, max_length=64, examples=["brizu"])
    escopos: list[EscopoVinculo] = Field(..., min_length=1)

    @field_validator("consumidor")
    @classmethod
    def _validar_slug(cls, valor: str) -> str:
        return _slug(valor)


class VinculoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    consumidor_id: uuid.UUID
    escopos: list[str]
    autorizado_por: str
    created_at: datetime
    revogado_em: datetime | None = None
    chave_prefixo: str | None = None
    chave_emitida_em: datetime | None = None


class VinculoCredencialOut(VinculoOut):
    api_key: str = Field(
        ...,
        description=(
            "Chave de tenant (X-API-Key) deste consumidor para o tenant vinculado, exibida uma única vez. Emitir "
            "de novo invalida a anterior."
        ),
    )


class UsoItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    dia: date
    tenant_id: uuid.UUID | None = None
    operacao: str
    total: int


class RelatorioUsoOut(BaseModel):
    consumidor_id: uuid.UUID
    inicio: date
    fim: date
    total_leitura: int
    total_escrita: int
    itens: list[UsoItemOut]


class EventoAuditoriaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID | None = None
    acao: str
    recurso_tipo: str
    recurso_id: str | None = None
    ator: str
    resultado: str | None = None
    criado_em: datetime
