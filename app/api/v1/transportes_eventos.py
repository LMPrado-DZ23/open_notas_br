"""Eventos de CT-e por rota: cancelamento e carta de correção.

Duas rotas pequenas sobre o serviço `app.cte.evento_servico`. O que a rota **não** aceita, de propósito:

- `protocolo` no corpo: o protocolo vem do documento gravado. Aceitar do cliente deixaria alguém "cancelar" com
  número inventado;
- `cnpj` no corpo: sai do XML assinado do CT-e. O evento tem de ser do emitente que emitiu;
- `chave` fora do caminho: a chave é o recurso, e é o que a consulta de autorização usa. No caminho ela tem
  44 dígitos ASCII (`[0-9]`, não `\\d`, que aceita dígitos de outros alfabetos); fora disso é 422.

O registro é o mesmo do CT-e OS (`app.cte.evento_registro`, MOC CT-e 4.00): cancelamento sempre com
`nSeqEvento = 1`, duplicidade é 631, a intenção é gravada antes do envio e o pedido repetido não retransmite.
XML do evento fora do XSD é 422 `REGRA_LEIAUTE`; SOAP Fault é 502 `AUTORIZADOR_RECUSOU`.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import obter_transporte
from app.api.v1.transportes import recusa_de_leiaute
from app.core.identificadores import ChaveDeAcesso
from app.core.transmissao import exigir_escopo_de_transmissao
from app.cte import evento as construtor
from app.cte.evento_registro import EventoRegistrado
from app.cte.evento_servico import registrar
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe.transporte import TransporteSOAP

router = APIRouter(prefix="/transportes", tags=["transporte"])

#: Chave de acesso do CT-e no caminho: 44 posições ASCII, letras só no CNPJ alfanumérico.
ChaveCTe = Annotated[ChaveDeAcesso, Path(description="chave de acesso do CT-e (44 posições)")]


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
    aceito: bool = Field(
        description=(
            "true para 135, 134 e 136 (registrado) e para 631 (duplicidade) quando ele responde ao pedido: "
            "cancelamento, que é único, ou repetição de tentativa pendente de mesmo conteúdo"
        )
    )
    duplicado: bool = Field(
        default=False,
        description="true quando o evento já existia: 631 do autorizador ou evento igual já aceito aqui",
    )
    comprovado: bool = Field(
        default=False,
        description="true quando há protocolo de registro e procEventoCTe (validado no XSD) gravados",
    )


async def _registrar(**kwargs: Any) -> EventoOut:
    try:
        resultado: EventoRegistrado = await registrar(**kwargs)
    except construtor.ErroLeiauteEventoCTe as exc:
        # Fora do XSD do evento: nada foi gravado nem transmitido.
        raise recusa_de_leiaute(exc, regra=construtor.REGRA_XSD) from exc
    return EventoOut(**asdict(resultado))


@router.post(
    "/cte/{chave}/cancelar",
    response_model=EventoOut,
    summary="Cancela um CT-e autorizado (evento 110111)",
)
async def cancelar_cte(
    chave: ChaveCTe,
    pedido: CancelamentoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    exigir_escopo_de_transmissao(tenant)
    return await _registrar(
        db=db,
        tenant=tenant,
        transporte=transporte,
        chave=chave,
        tipo_evento=construtor.TIPO_CANCELAMENTO,
        ambiente=pedido.ambiente,
        justificativa=pedido.justificativa,
    )


@router.post(
    "/cte/{chave}/carta-correcao",
    response_model=EventoOut,
    summary="Registra carta de correção de um CT-e autorizado (evento 110110)",
)
async def carta_correcao_cte(
    chave: ChaveCTe,
    pedido: CartaCorrecaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    exigir_escopo_de_transmissao(tenant)
    return await _registrar(
        db=db,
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


__all__ = ["router"]
