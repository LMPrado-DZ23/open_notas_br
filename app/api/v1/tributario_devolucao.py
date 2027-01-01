"""`POST /v1/tributario/devolucao/calcular`: a parte devolvida de uma nota, pronta para o pedido da `/v2`.

Só calcula: nada é gravado, e nada sai para a rede. O motor está em `app.contrato_v2.tributos_devolucao`.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import tenant_atual
from app.contrato_v2 import calculo_fora_do_laco, tributos_devolucao
from app.contrato_v2.calculo_fora_do_laco import ComoVeio
from app.contrato_v2.tributos_devolucao_schemas import (
    ForaDosCamposOut,
    ProntoParaDevolverOut,
    TributosDaDevolucaoIn,
)
from app.contrato_v2.tributos_venda_schemas import (
    AcrescimosOut,
    AvisoDaVendaOut,
    PendenciaDaVendaOut,
    RecusaDaVendaOut,
    Situacao,
)
from app.db.models.tenant import Tenant

router = APIRouter(prefix="/tributario", tags=["tributario"])


class ItemDaDevolucaoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    item: int = Field(description="posição no pedido, a partir de 1")
    situacao: Situacao
    v2: dict[str, Any] | None = Field(description="o item inteiro, para o pedido /v2")
    pendencias: list[PendenciaDaVendaOut]
    recusas: list[RecusaDaVendaOut]


class TributosDaDevolucaoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    situacao: Situacao
    crt: str
    v2: ProntoParaDevolverOut | None = Field(
        description="partes prontas do pedido /v2; null enquanto houver pendência ou recusa"
    )
    valor_da_nota_cents: int | None = Field(
        description="total da nota de devolução. O pagamento dela é 0 (tPag 90)"
    )
    valor_a_devolver_cents: int | None = Field(
        description="o dinheiro desta parte: mercadoria menos desconto, mais frete, outras despesas e impostos cobrados por "
        "fora na nota original, inclusive os que esta nota não leva nos campos"
    )
    acrescimos: AcrescimosOut | None
    fora_dos_campos: ForaDosCamposOut
    itens: list[ItemDaDevolucaoOut]
    avisos: list[AvisoDaVendaOut]


@router.post(
    "/devolucao/calcular",
    response_model=TributosDaDevolucaoOut,
    summary="Tributos da devolução, total ou em partes, pelos valores da nota original",
    responses={
        422: {"description": "PEDIDO_INVALIDO: formato ou chave de acesso inválida"},
        503: {
            "description": "CALCULO_OCUPADO: a empresa já tem um cálculo grande em andamento e três em espera; repetir após `Retry-After`"
        },
    },
)
async def calcular_devolucao(
    request: Request,
    pedido: Annotated[Any, Body(), ComoVeio(TributosDaDevolucaoIn)],
    tenant: Tenant = Depends(tenant_atual),
) -> Response:
    return await calculo_fora_do_laco.responder(devolucao_em_json, request, pedido)


def devolucao_em_json(corpo: bytes) -> bytes:
    pedido = calculo_fora_do_laco.ler(TributosDaDevolucaoIn, corpo)
    return tributos_da_devolucao(pedido).model_dump_json().encode()


def tributos_da_devolucao(pedido: TributosDaDevolucaoIn) -> TributosDaDevolucaoOut:
    return TributosDaDevolucaoOut.model_validate(tributos_devolucao.calcular(pedido))
