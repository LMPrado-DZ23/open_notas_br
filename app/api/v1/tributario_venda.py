"""`POST /v1/tributario/venda/calcular`: os tributos da venda inteira, prontos para o pedido da `/v2`.

Só calcula: nada é gravado, e nada sai para a rede. O motor está em `app.contrato_v2.tributos_venda`.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.deps import tenant_atual
from app.api.v1.tributario import MemoriaRegimeOut, memoria_out
from app.contrato_v2 import tributos_venda
from app.contrato_v2.tributos_venda_schemas import (
    AcrescimosOut,
    AvisoDaVendaOut,
    PendenciaDaVendaOut,
    ProntoParaV2Out,
    RecusaDaVendaOut,
    Situacao,
    TributosDaVendaIn,
)
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.tenant import Tenant
from app.tributario.regimes import ErroDeEntrada

router = APIRouter(prefix="/tributario", tags=["tributario"])


class ItemDaVendaOut(BaseModel):
    item: int = Field(description="posição no pedido, a partir de 1")
    situacao: Situacao
    v2: dict[str, Any] | None = Field(description="campos do item para o pedido /v2")
    memoria: list[MemoriaRegimeOut]
    pendencias: list[PendenciaDaVendaOut]
    recusas: list[RecusaDaVendaOut]


class TributosDaVendaOut(BaseModel):
    situacao: Situacao
    crt: str
    v2: ProntoParaV2Out | None = Field(
        description="`emitente` (para juntar ao da loja), `itens`, `total` e `calculo` do pedido /v2; null enquanto houver pendência ou recusa"
    )
    valor_das_mercadorias_cents: int = Field(
        description="soma de quantidade x preço, serviços incluídos, antes de desconto, frete e tributo"
    )
    acrescimos: AcrescimosOut | None
    valor_da_nota_cents: int | None
    total_a_pagar_cents: int | None = Field(
        description="o que `pag.detPag` tem de fechar; 0 quando a nota não cobra nada, com a razão ao lado"
    )
    razao_do_total: str | None = Field(description="por que o total a pagar é 0")
    itens: list[ItemDaVendaOut]
    pendencias: list[PendenciaDaVendaOut] = Field(description="o que falta no cabeçalho")
    avisos: list[AvisoDaVendaOut]


@router.post(
    "/venda/calcular",
    response_model=TributosDaVendaOut,
    summary="Tributos da venda inteira, prontos para o pedido /v2 da NF-e e da NFC-e",
    responses={
        422: {
            "description": "PEDIDO_INVALIDO: formato, desconto maior que a venda, frete sem mercadoria, item sem valor ou total que não cabe no leiaute (com `motivo`)"
        }
    },
)
def calcular_venda(
    pedido: TributosDaVendaIn, tenant: Tenant = Depends(tenant_atual)
) -> TributosDaVendaOut:
    """Síncrona de propósito: uma venda grande é só conta, e roda fora do laço de eventos."""
    try:
        venda = tributos_venda.calcular(pedido)
    except ErroDeEntrada as exc:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc), motivo=exc.motivo
        ) from exc
    return TributosDaVendaOut(
        situacao=venda.situacao,
        crt=venda.crt,
        v2=venda.v2,
        valor_das_mercadorias_cents=venda.valor_das_mercadorias_cents,
        acrescimos=venda.acrescimos,
        valor_da_nota_cents=venda.valor_da_nota_cents,
        total_a_pagar_cents=venda.total_a_pagar_cents,
        razao_do_total=venda.razao_do_total,
        itens=[
            ItemDaVendaOut(
                item=i.item,
                situacao=i.situacao,
                v2=i.v2,
                memoria=[memoria_out(linha) for linha in i.memoria],
                pendencias=list(i.pendencias),
                recusas=list(i.recusas),
            )
            for i in venda.itens
        ],
        pendencias=list(venda.pendencias),
        avisos=list(venda.avisos),
    )
