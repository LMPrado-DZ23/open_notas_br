"""Eventos de CT-e por rota: cancelamento e carta de correção.

Duas rotas pequenas sobre o serviço `app.cte.evento_servico`. O que a rota **não** aceita, de propósito:

- `protocolo` no corpo: o protocolo vem do documento gravado. Aceitar do cliente deixaria alguém "cancelar" com
  número inventado;
- `cnpj` no corpo: sai do XML assinado do CT-e. O evento tem de ser do emitente que emitiu;
- `chave` fora do caminho: a chave é o recurso, e é o que a consulta de autorização usa.
"""

from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import _exigir_escopo_de_transmissao, obter_transporte
from app.cte import evento as construtor
from app.cte.evento_servico import registrar
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe.transporte import TransporteSOAP

router = APIRouter(prefix="/transportes", tags=["transporte"])


def _ambiente() -> str | None:
    """Campo comum: o evento vai ao ambiente do CT-e gravado. Se vier, só confirma — divergente é 422."""
    return Field(
        default=None,
        pattern="^(homologacao|producao)$",
        description=(
            "opcional; o evento vai ao ambiente em que o CT-e foi autorizado, e valor divergente é recusado. "
            "Produção exige autorização escrita do dono (A6)"
        ),
    )


class CancelamentoIn(BaseModel):
    justificativa: str = Field(
        min_length=construtor.JUSTIFICATIVA_MIN,
        max_length=construtor.JUSTIFICATIVA_MAX,
        description="motivo do cancelamento, de 15 a 255 caracteres",
    )
    ambiente: str | None = _ambiente()


class CorrecaoIn(BaseModel):
    grupo: str = Field(min_length=1, max_length=construtor.GRUPO_MAX)
    campo: str = Field(min_length=1, max_length=construtor.CAMPO_MAX)
    valor: str = Field(min_length=1, max_length=construtor.VALOR_MAX)
    item: int | None = Field(default=None, ge=1)


class CartaCorrecaoIn(BaseModel):
    correcoes: list[CorrecaoIn] = Field(min_length=1, max_length=20)
    ambiente: str | None = _ambiente()


class EventoOut(BaseModel):
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str
    motivo: str | None = None
    protocolo: str | None = None
    aceito: bool = Field(description="true para 135 (registrado) e 573 (duplicado)")
    duplicado: bool = False


@router.post(
    "/cte/{chave}/cancelar",
    response_model=EventoOut,
    summary="Cancela um CT-e autorizado (evento 110111)",
)
async def cancelar_cte(
    chave: str,
    pedido: CancelamentoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    _exigir_escopo_de_transmissao(tenant)
    resultado = await registrar(
        db,
        tenant=tenant,
        transporte=transporte,
        chave=chave,
        tipo_evento=construtor.TIPO_CANCELAMENTO,
        ambiente=pedido.ambiente,
        justificativa=pedido.justificativa,
    )
    return EventoOut(**asdict(resultado))


@router.post(
    "/cte/{chave}/carta-correcao",
    response_model=EventoOut,
    summary="Registra carta de correção de um CT-e autorizado (evento 110110)",
)
async def carta_correcao_cte(
    chave: str,
    pedido: CartaCorrecaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    _exigir_escopo_de_transmissao(tenant)
    resultado = await registrar(
        db,
        tenant=tenant,
        transporte=transporte,
        chave=chave,
        tipo_evento=construtor.TIPO_CARTA_CORRECAO,
        ambiente=pedido.ambiente,
        correcoes=tuple(
            construtor.Correcao(
                grupo=item.grupo, campo=item.campo, valor=item.valor, item=item.item
            )
            for item in pedido.correcoes
        ),
    )
    return EventoOut(**asdict(resultado))


__all__ = ["router"]
