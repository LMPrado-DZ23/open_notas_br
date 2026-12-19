"""Eventos do tomador sobre CT-e e CT-e OS **recebidos**: prestação em desacordo e seu cancelamento.

Quatro rotas sobre `app.cte.evento_tomador`. O evento é de quem recebeu o documento pela distribuição DF-e e é o
tomador do serviço: o CT-e vem de `documentos_recebidos` (sem ele, `DOCUMENTO_RECEBIDO_NAO_ENCONTRADO`), o CNPJ
do autor sai do XML do documento e o certificado tem de ser do CNPJ base do tomador. O que a rota **não** aceita:
CNPJ, protocolo do CT-e ou órgão no corpo.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, Path
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import obter_transporte
from app.api.v1.transportes import recusa_de_leiaute
from app.api.v1.transportes_eventos import EventoOut, ProtocoloEvento, _ambiente
from app.contrato_v2.tipos import Estrito
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.identificadores import ChaveDeAcesso
from app.core.transmissao import exigir_escopo_de_transmissao
from app.cte import evento as construtor
from app.cte import evento_tomador as tomador
from app.cte.evento_registro import PerfilEvento
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe.transporte import TransporteSOAP

router = APIRouter(prefix="/transportes", tags=["transporte"])

Chave = Annotated[
    ChaveDeAcesso, Path(description="chave de acesso (44 posições; CNPJ alfanumérico aceito)")
]


class DesacordoIn(Estrito):
    observacao: str = Field(
        min_length=15,
        max_length=255,
        description="observações do tomador sobre o desacordo, de 15 a 255 caracteres (xObs)",
    )
    ambiente: str | None = _ambiente()


class CancelamentoDesacordoIn(Estrito):
    protocolo_desacordo: ProtocoloEvento = Field(
        description=(
            "protocolo do desacordo a cancelar, como devolvido por POST .../desacordo; tem de ser de "
            "desacordo registrado e ativo deste documento (866)"
        )
    )
    ambiente: str | None = _ambiente()


async def _registrar(
    *,
    perfil: PerfilEvento,
    chave: str,
    pedido: tomador.Pedido,
    ambiente: str | None,
    tenant: Tenant,
    db: AsyncSession,
    transporte: TransporteSOAP,
) -> EventoOut:
    exigir_escopo_de_transmissao(tenant)
    if chave[20:22] != perfil.modelo:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"a chave é do modelo {chave[20:22]}, e esta rota é do {perfil.rotulo} (modelo {perfil.modelo})",
        )
    try:
        resultado = await tomador.registrar(
            db,
            perfil=perfil,
            tenant=tenant,
            transporte=transporte,
            chave=chave,
            pedido=pedido,
            ambiente=ambiente,
        )
    except construtor.ErroLeiauteEventoCTe as exc:
        raise recusa_de_leiaute(exc, regra=construtor.REGRA_XSD) from exc
    return EventoOut(**asdict(resultado))


@router.post(
    "/cte/{chave}/desacordo",
    response_model=EventoOut,
    summary="Tomador declara a prestação do CT-e recebido em desacordo (evento 610110)",
)
async def desacordo_cte(
    chave: Chave,
    pedido: DesacordoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    return await _registrar(
        perfil=tomador.PERFIL_CTE,
        chave=chave,
        pedido=tomador.Desacordo(pedido.observacao),
        ambiente=pedido.ambiente,
        tenant=tenant,
        db=db,
        transporte=transporte,
    )


@router.post(
    "/cte/{chave}/desacordo/cancelar",
    response_model=EventoOut,
    summary="Tomador cancela o desacordo do CT-e recebido (evento 610111)",
)
async def cancelar_desacordo_cte(
    chave: Chave,
    pedido: CancelamentoDesacordoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    return await _registrar(
        perfil=tomador.PERFIL_CTE,
        chave=chave,
        pedido=tomador.CancelamentoDesacordo(pedido.protocolo_desacordo),
        ambiente=pedido.ambiente,
        tenant=tenant,
        db=db,
        transporte=transporte,
    )


@router.post(
    "/cte-os/{chave}/desacordo",
    response_model=EventoOut,
    summary="Tomador declara a prestação do CT-e OS recebido em desacordo (evento 610110)",
)
async def desacordo_cteos(
    chave: Chave,
    pedido: DesacordoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    return await _registrar(
        perfil=tomador.PERFIL_CTEOS,
        chave=chave,
        pedido=tomador.Desacordo(pedido.observacao),
        ambiente=pedido.ambiente,
        tenant=tenant,
        db=db,
        transporte=transporte,
    )


@router.post(
    "/cte-os/{chave}/desacordo/cancelar",
    response_model=EventoOut,
    summary="Tomador cancela o desacordo do CT-e OS recebido (evento 610111)",
)
async def cancelar_desacordo_cteos(
    chave: Chave,
    pedido: CancelamentoDesacordoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoOut:
    return await _registrar(
        perfil=tomador.PERFIL_CTEOS,
        chave=chave,
        pedido=tomador.CancelamentoDesacordo(pedido.protocolo_desacordo),
        ambiente=pedido.ambiente,
        tenant=tenant,
        db=db,
        transporte=transporte,
    )


__all__ = ["router"]
