"""Rotas de apuração e guias.

Apuração é consolidação do que foi autorizado; guia é o documento de pagamento.
Separar as duas é deliberado: consolidar pode ser refeito a qualquer momento
(idempotente por tenant+competência+provedor). A guia de hoje é simulada, e a
rota dela é recusada em produção.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.limites import Deslocamento
from app.assessment import service
from app.assessment.providers import ErroDeGuia
from app.assessment.schemas import (
    ApuracaoDetalheOut,
    ApuracaoIn,
    ApuracaoOut,
    GuiaOut,
)
from app.assessment.service import (
    ApuracaoComGuia,
    ApuracaoPendente,
    ErroDeApuracao,
)
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.simulacao import exigir_simulacao_fiscal_habilitada, simulacao_fiscal_permitida
from app.db.models.tenant import Tenant
from app.db.session import get_session

HTTP_404 = 404
HTTP_422 = 422

router = APIRouter(tags=["apuracao"])


def _valor(total: Decimal | None) -> str | None:
    return None if total is None else str(Decimal(total).quantize(Decimal("0.01")))


def mostrar_guia_simulada(settings: Annotated[Settings, Depends(get_settings)]) -> bool:
    """Toda guia gravada é sintética: onde a simulação não vale, a que já existir (gravada antes da trava, ou em banco
    trazido de um ambiente de simulação) não sai em leitura nenhuma."""
    return simulacao_fiscal_permitida(settings)


MostrarGuia = Annotated[bool, Depends(mostrar_guia_simulada)]


def _saida(apuracao, *, mostrar_guia: bool) -> ApuracaoOut:
    return ApuracaoOut(
        id=apuracao.id,
        competencia=apuracao.competencia,
        provedor=apuracao.provedor,
        status=apuracao.status,
        total_servicos=str(Decimal(apuracao.total_servicos).quantize(Decimal("0.01"))),
        # Pendente: nulo, nunca "0.00" — zero seria lido como valor apurado.
        total_iss=_valor(apuracao.total_iss),
        total_tributos=_valor(apuracao.total_tributos),
        quantidade_documentos=apuracao.quantidade_documentos,
        avisos=list((apuracao.payload or {}).get("avisos", [])),
        pendencias=service.pendencias_de(apuracao),
        fonte_aliquota_ibscbs=(apuracao.payload or {}).get("fonte_aliquota_ibscbs"),
        guia_numero=apuracao.guia_numero if mostrar_guia else None,
        vencimento=apuracao.vencimento if mostrar_guia else None,
        linha_digitavel=apuracao.linha_digitavel if mostrar_guia else None,
        erro=apuracao.erro,
        created_at=apuracao.created_at,
        updated_at=apuracao.updated_at,
    )


@router.post(
    "/apuracoes",
    response_model=ApuracaoOut,
    summary="Consolida a competência (só documentos autorizados)",
    description=(
        "Em 01 e 02/2027 a CBS e o IBS são zero: a incidência começa em 01/03/2027 (comunicado conjunto RFB/CGIBS de "
        "23/12/2026). IBS/CBS pela tabela oficial do ano; sem ela, pela alíquota informada em PUT "
        "/v1/me/aliquotas-ibscbs/{ano} ou, em 2027, pelo padrão publicado (CBS 10,4% e IBS 0,1%), e a origem sai em `fonte_aliquota_ibscbs`. Apuração com fatura cujo "
        "IBS/CBS não pôde ser calculado (ano sem alíquota oficial nem informada: ALIQUOTA_REFERENCIA_AUSENTE; "
        "qualquer outra recusa do motor ou desconto acima do valor: CALCULO_TRIBUTARIO_INVALIDO) sai com "
        "`status=pending`, `total_tributos=null` e a causa por fatura em `pendencias`; não é fechamento. "
        "Fatura com desconto acima do valor deixa também `total_iss=null` (ISS indeterminado). Município sem "
        "`aliquota_iss` configurada no ambiente: cada fatura vira ALIQUOTA_ISS_AUSENTE, com `total_iss=null` e "
        "`total_tributos=null` (o ISS entra na base do IBS/CBS); alíquota configurada como zero calcula e fecha."
    ),
    responses={422: {"description": "Competência inválida"}},
)
async def consolidar(
    dados: ApuracaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    *,
    mostrar_guia: MostrarGuia,
) -> ApuracaoOut:
    try:
        apuracao = await service.consolidar(
            db,
            tenant.id,
            dados.competencia,
            provedor=dados.provedor,
            ambiente=dados.ambiente,
        )
        await db.commit()
    except ApuracaoComGuia as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    await db.refresh(apuracao)
    return _saida(apuracao, mostrar_guia=mostrar_guia)


@router.get(
    "/apuracoes",
    response_model=list[ApuracaoOut],
    summary="Lista as apurações do tenant",
)
async def listar(
    limite: int = Query(default=50, ge=1, le=200),
    deslocamento: Deslocamento = 0,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    *,
    mostrar_guia: MostrarGuia,
) -> list[ApuracaoOut]:
    apuracoes = await service.listar(db, tenant.id, limite=limite, deslocamento=deslocamento)
    return [_saida(a, mostrar_guia=mostrar_guia) for a in apuracoes]


@router.get(
    "/apuracoes/{apuracao_id}",
    response_model=ApuracaoDetalheOut,
    summary="Detalhe da apuração, com avisos e alíquota usada",
)
async def detalhar(
    apuracao_id: uuid.UUID,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    *,
    mostrar_guia: MostrarGuia,
) -> ApuracaoDetalheOut:
    try:
        apuracao = await service.por_id(db, tenant.id, apuracao_id)
    except ErroDeApuracao as exc:
        raise HTTPException(status_code=HTTP_404, detail=str(exc)) from exc

    base = _saida(apuracao, mostrar_guia=mostrar_guia)
    payload = apuracao.payload
    if payload is not None and not mostrar_guia:
        payload = {chave: valor for chave, valor in payload.items() if chave != "guia"}
    return ApuracaoDetalheOut(**base.model_dump(), payload=payload)


@router.post(
    "/apuracoes/{apuracao_id}/guia",
    response_model=GuiaOut,
    summary="Gera a guia **simulada** da apuração (recusada em produção)",
    # Número e linha digitável são sintéticos: ninguém pode recebê-los como guia de pagamento.
    dependencies=[Depends(exigir_simulacao_fiscal_habilitada)],
    responses={
        403: {
            "description": "SIMULACAO_FISCAL_DESABILITADA: em produção, ou sem a simulação fiscal habilitada"
        },
        409: {
            "description": "APURACAO_PENDENTE: apuração pendente não gera guia (`pendencias` no corpo)"
        },
        422: {"description": "Provedor não conseguiu gerar (ex.: municipal sem layout)"},
    },
)
async def gerar_guia(
    apuracao_id: uuid.UUID,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> GuiaOut:
    try:
        apuracao = await service.por_id(db, tenant.id, apuracao_id)
    except ErroDeApuracao as exc:
        raise HTTPException(status_code=HTTP_404, detail=str(exc)) from exc

    try:
        guia = await service.gerar_guia(db, apuracao)
        await db.commit()
    except ApuracaoPendente as exc:
        raise ErroDeCliente(
            CodigoErro.APURACAO_PENDENTE, detalhe=str(exc), pendencias=exc.pendencias
        ) from exc
    except ErroDeGuia as exc:
        await db.commit()  # preserva status FALHOU e o motivo
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc

    return GuiaOut(**guia.to_dict())
