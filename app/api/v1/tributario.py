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
from app.tributario.simulacao import RegraTributo, simular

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


class ItemSimulacaoIn(BaseModel):
    descricao: str | None = Field(default=None, max_length=120)
    quantidade: Decimal = Field(gt=0)
    valor_unitario: Decimal = Field(ge=0)
    base: Decimal | None = Field(
        default=None, ge=0, description="base alternativa ao total do item"
    )


class RegraIn(BaseModel):
    tributo: Tributo
    aliquota: Decimal = Field(ge=0, le=100, description="alíquota em PERCENTUAL: 18 = 18%")


class SimulacaoIn(BaseModel):
    itens: list[ItemSimulacaoIn] = Field(min_length=1, max_length=990)
    tributos: list[RegraIn] = Field(
        min_length=1,
        description="alíquotas informadas pelo chamador: o motor não define alíquota",
    )


class TributoCalculadoOut(BaseModel):
    tributo: Tributo
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    modo: str


class ItemSimuladoOut(BaseModel):
    descricao: str | None
    quantidade: Decimal
    valor_unitario: Decimal
    valor_total: Decimal
    base: Decimal
    tributos: list[TributoCalculadoOut]
    total_tributos: Decimal


class SimulacaoOut(BaseModel):
    itens: list[ItemSimuladoOut]
    valor_produtos: Decimal
    total_tributos: Decimal
    total_documento: Decimal
    memoria: dict[str, str]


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


@router.post(
    "/simular",
    response_model=SimulacaoOut,
    summary="Pré-visualiza o documento: valores e tributos por item, com memória, antes de emitir",
)
async def simular_documento(
    pedido: SimulacaoIn,
    tenant: Tenant = Depends(tenant_atual),
) -> SimulacaoOut:
    # O schema já barra os casos que o serviço também barra (lista vazia, quantidade zero, alíquota > 100):
    # o `ErroDeCliente` do serviço existe para quem chama a função direto, e o tratamento global do app
    # transforma em resposta com código do catálogo. Sem `try/except` redundante aqui.
    resultado = simular(
        itens=[item.model_dump() for item in pedido.itens],
        regras=[RegraTributo(regra.tributo, regra.aliquota) for regra in pedido.tributos],
    )

    return SimulacaoOut(
        itens=[
            ItemSimuladoOut(
                descricao=item.descricao,
                quantidade=item.quantidade,
                valor_unitario=item.valor_unitario,
                valor_total=item.valor_total,
                base=item.base,
                tributos=[
                    TributoCalculadoOut(
                        tributo=memoria.tributo,
                        base=memoria.base,
                        aliquota=memoria.aliquota,
                        valor=memoria.valor,
                        modo=memoria.modo,
                    )
                    for memoria in item.tributos
                ],
                total_tributos=item.total_tributos,
            )
            for item in resultado.itens
        ],
        valor_produtos=resultado.valor_produtos,
        total_tributos=resultado.total_tributos,
        total_documento=resultado.total_documento,
        memoria=resultado.memoria,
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
