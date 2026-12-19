"""Contratos do multiconsumidor (ADR 0015).

Chave em claro aparece **só** nas respostas de emissão (`ConsumidorCriadoOut`, `CredencialConsumidorEmitidaOut`,
`TenantDoConsumidorCriadoOut`, `VinculoCredencialOut`). Nenhuma saída traz hash, e a visão de tenant para o
consumidor não traz o prefixo da chave do dono.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime
from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.consumidores.escopos import (
    ESCOPOS_CONSUMIDOR,
    ESCOPOS_DELEGADOS,
    EscopoConsumidor,
    EscopoVinculo,
)
from app.consumidores.service import Relacao
from app.contrato_v2.tipos import Estrito
from app.core.ufs import siglas
from app.exportacao.tipos import Direcao, Documento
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


class ConsumidorCreate(Estrito):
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


class ConsumidorAjusteIn(Estrito):
    """Ajuste de plataforma: suspender/reativar e definir a cota. Campo ausente não muda; `null` na cota volta ao
    padrão da configuração. Suspender desliga a credencial do consumidor **e** as chaves dos tenants dele."""

    status: Literal["ativo", "suspenso"] | None = None
    limite_requisicoes_por_minuto: int | None = Field(default=None, ge=1, le=1_000_000)


class CredencialConsumidorIn(Estrito):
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


class EmpresaIn(Estrito):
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


class EstabelecimentoIn(Estrito):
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


class DelegacaoIn(Estrito):
    """Acesso delegado (o "módulo do contador", ADR 0025): o que o terceiro pode ler e exportar.

    Sem `inicio`/`fim`, qualquer período; com eles, a exportação pedida precisa caber na janela.
    """

    documentos: list[Documento] = Field(..., min_length=1)
    direcoes: list[Direcao] = Field(..., min_length=1)
    inicio: AwareDatetime | None = None
    fim: AwareDatetime | None = None

    @model_validator(mode="after")
    def _validar_janela(self) -> Self:
        if self.inicio is not None and self.fim is not None and self.fim < self.inicio:
            raise ValueError("`fim` da delegação é anterior ao `inicio`")
        return self

    def para_banco(self) -> dict[str, object]:
        return {
            "documentos": sorted(set(self.documentos)),
            "direcoes": sorted(set(self.direcoes)),
            "inicio": self.inicio.astimezone(UTC).isoformat() if self.inicio else None,
            "fim": self.fim.astimezone(UTC).isoformat() if self.fim else None,
        }


class VinculoIn(Estrito):
    """O tenant autoriza outro consumidor. `escopos` precisa de pelo menos um: vínculo sem escopo não serve.

    Com `delegacao`, é **acesso delegado** (ADR 0025): só `leitura` e `exportacao`, só as rotas de exportação, só os
    documentos, direções e período da delegação. `exportacao` exige `delegacao`. `expira_em` vale para qualquer
    vínculo: vencido, a credencial deixa de autenticar.
    """

    consumidor: str = Field(..., min_length=2, max_length=64, examples=["brizu"])
    escopos: list[EscopoVinculo] = Field(..., min_length=1)
    expira_em: AwareDatetime | None = Field(
        default=None, description="Prazo do vínculo; vencido, a credencial deixa de valer"
    )
    delegacao: DelegacaoIn | None = None

    @field_validator("consumidor")
    @classmethod
    def _validar_slug(cls, valor: str) -> str:
        return _slug(valor)

    @field_validator("expira_em")
    @classmethod
    def _validar_prazo(cls, valor: AwareDatetime | None) -> AwareDatetime | None:
        if valor is not None and valor <= datetime.now(UTC):
            raise ValueError("`expira_em` precisa estar no futuro")
        return valor

    @model_validator(mode="after")
    def _validar_delegacao(self) -> Self:
        if self.delegacao is not None:
            fora = sorted(set(self.escopos) - ESCOPOS_DELEGADOS)
            if fora:
                raise ValueError(
                    "acesso delegado só aceita os escopos `leitura` e `exportacao`; recusados: "
                    + ", ".join(fora)
                )
        elif "exportacao" in self.escopos:
            raise ValueError(
                "o escopo `exportacao` só existe no acesso delegado: informe `delegacao`"
            )
        return self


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
    expira_em: datetime | None = None
    delegacao: dict[str, object] | None = None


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
