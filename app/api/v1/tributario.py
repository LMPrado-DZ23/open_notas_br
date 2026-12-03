"""Rotas do motor tributário: calcular tributo e consultar códigos fiscais.

Duas rotas, dois propósitos:

- `POST /v1/tributario/calcular`: aritmética com memória. Recebe **base e alíquota** e devolve valor, casas,
  modo de arredondamento e as fontes. Não recebe alíquota de tabela nossa porque não temos tabela oficial —
  e inventar alíquota é exatamente o que a regra A4 proíbe;
- `GET /v1/tributario/codigos/{grupo}`: catálogo de CST/CSOSN por grupo, derivado do XSD oficial.

Nenhuma das duas toca autorizador: são cálculo e consulta de referência. Continuam exigindo credencial porque
todo `/v1` exige, e porque o catálogo é ativo comercial.
"""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.api.deps import tenant_atual
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.tenant import Tenant
from app.tributario.calculo import (
    FONTE_CASAS,
    FONTE_MODO,
    CalculoInvalido,
    Tributo,
    calcular,
)
from app.tributario.codigos import CodigoInvalido, codigos, grupos

router = APIRouter(prefix="/tributario", tags=["tributario"])


class CalculoIn(BaseModel):
    tributo: Tributo
    base: Decimal = Field(gt=0, description="base de cálculo, em reais")
    aliquota: Decimal = Field(
        ge=0,
        le=100,
        description="alíquota em PERCENTUAL: 18 significa 18%",
    )


class CalculoOut(BaseModel):
    tributo: Tributo
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    casas: int = Field(description="casas decimais aplicadas (leiaute exige 2)")
    modo: str = Field(description="modo de arredondamento aplicado")
    fonte_casas: str
    fonte_modo: str


class CodigosOut(BaseModel):
    tag: str
    grupo: str
    codigos: list[str]


@router.post(
    "/calcular",
    response_model=CalculoOut,
    summary="Calcula um tributo a partir de base e alíquota informadas",
)
async def calcular_tributo(
    pedido: CalculoIn,
    tenant: Tenant = Depends(tenant_atual),
) -> CalculoOut:
    try:
        memoria = calcular(tributo=pedido.tributo, base=pedido.base, aliquota=pedido.aliquota)
    except CalculoInvalido as exc:
        # Erro de entrada é 422 com código estável, não 500: o integrador precisa saber o que corrigir.
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    return CalculoOut(
        tributo=memoria.tributo,
        base=memoria.base,
        aliquota=memoria.aliquota,
        valor=memoria.valor,
        casas=memoria.casas,
        modo=memoria.modo,
        fonte_casas=memoria.fonte_casas,
        fonte_modo=memoria.fonte_modo,
    )


@router.get(
    "/codigos/{grupo}",
    response_model=CodigosOut,
    summary="Lista os códigos fiscais oficiais de um grupo (ex.: ICMS40, PISNT, ICMSSN101)",
)
async def listar_codigos(
    grupo: str,
    tag: str = Query(default="CST", description="CST ou CSOSN"),
    tenant: Tenant = Depends(tenant_atual),
) -> CodigosOut:
    try:
        valores = codigos(grupo, tag)
    except CodigoInvalido as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    return CodigosOut(tag=tag, grupo=grupo, codigos=list(valores))


@router.get(
    "/grupos",
    response_model=list[str],
    summary="Lista os grupos de código disponíveis para uma tag",
)
async def listar_grupos(
    tag: str = Query(default="CST"),
    tenant: Tenant = Depends(tenant_atual),
) -> list[str]:
    try:
        return list(grupos(tag))
    except CodigoInvalido as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc


__all__ = ["FONTE_CASAS", "FONTE_MODO", "router"]
