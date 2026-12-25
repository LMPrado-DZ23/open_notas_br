"""Alíquotas de IBS/CBS informadas pelo contribuinte (`/v1/me/aliquotas-ibscbs/{ano}`).

A tabela oficial só tem 2026. Em 2027 a apuração usa o padrão do comunicado conjunto RFB/CGIBS de 23/12/2026, a não ser que o
contribuinte informe a dele (redutores, por exemplo); de 2028 em diante ela fica
pendente até o contribuinte informar as alíquotas do ano **com o ato que as sustenta**. A tabela oficial
vence sempre — gravar para ano que a tem é recusado com `ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE`.

O `tenant_id` vem da API key, como em toda rota `/v1/me`; escrita exige o escopo `emissao`, leitura o
`leitura`. Gravar e apagar deixam evento na trilha de auditoria com a credencial, o ano e as alíquotas.
Mudar ou apagar não altera apuração já consolidada: só reconsolidar usa o valor novo.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.assessment import aliquotas
from app.assessment.aliquotas import (
    ANO_FINAL,
    ANO_INICIAL,
    AliquotaComReferenciaOficial,
    AliquotaInformadaAusente,
)
from app.assessment.schemas import AliquotaIbsCbsIn, AliquotaIbsCbsOut
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.tax import TenantAliquotaIbsCbs
from app.db.models.tenant import Tenant
from app.db.session import get_session

router = APIRouter(tags=["tributacao"])

ROTA = "/me/aliquotas-ibscbs/{ano}"
RECURSO = "aliquota_ibscbs"

Ano = Path(
    ...,
    ge=ANO_INICIAL,
    le=ANO_FINAL,
    description="Ano do fato gerador. Antes de 2026 não há IBS/CBS (LC 214/2025, art. 346).",
)


def _saida(registro: TenantAliquotaIbsCbs) -> AliquotaIbsCbsOut:
    return AliquotaIbsCbsOut(
        ano=registro.ano,
        aliquota_cbs=aliquotas.texto(registro.aliquota_cbs),
        aliquota_ibs=aliquotas.texto(registro.aliquota_ibs),
        fonte_ato=registro.fonte_ato,
        informado_por=registro.informado_por,
        ignorada_pela_referencia_oficial=aliquotas.tem_tabela_oficial(registro.ano),
        created_at=registro.created_at,
        updated_at=registro.updated_at,
    )


def _detalhe(registro: TenantAliquotaIbsCbs) -> dict[str, object]:
    return {
        "ano": registro.ano,
        "aliquota_cbs": aliquotas.texto(registro.aliquota_cbs),
        "aliquota_ibs": aliquotas.texto(registro.aliquota_ibs),
    }


def _ausente(exc: AliquotaInformadaAusente) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.ALIQUOTA_INFORMADA_NAO_ENCONTRADA, detalhe=str(exc), ano=exc.ano
    )


@router.put(
    ROTA,
    response_model=AliquotaIbsCbsOut,
    summary="Grava as alíquotas de IBS/CBS de um ano sem referência oficial (idempotente)",
    description=(
        "A apuração do ano passa a fechar com estas alíquotas (em 2027, no lugar do padrão do comunicado conjunto "
        "RFB/CGIBS de 23/12/2026), e declara a origem em "
        "`fonte_aliquota_ibscbs`. Repetir o mesmo corpo não muda nada. Apuração já consolidada não muda: "
        "reconsolide em POST /v1/apuracoes (com guia emitida continua 409)."
    ),
    responses={
        409: {"description": "ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE: o ano tem referência oficial"},
        422: {"description": "Ano fora de 2026..2100, alíquota fora de 0..1 ou `fonte_ato` vazio"},
    },
)
async def definir(
    dados: AliquotaIbsCbsIn,
    ano: int = Ano,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> AliquotaIbsCbsOut:
    try:
        registro, resultado = await aliquotas.definir(
            db,
            tenant.id,
            ano,
            aliquota_cbs=dados.aliquota_cbs,
            aliquota_ibs=dados.aliquota_ibs,
            fonte_ato=dados.fonte_ato,
            informado_por=tenant.api_key_prefix,
        )
    except AliquotaComReferenciaOficial as exc:
        raise ErroDeCliente(
            CodigoErro.ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE, detalhe=str(exc), ano=exc.ano
        ) from exc
    await auditoria.registrar(
        db,
        acao=f"{RECURSO}.definir",
        recurso_tipo=RECURSO,
        recurso_id=str(ano),
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado=resultado,
        detalhe=_detalhe(registro),
    )
    await db.commit()
    await db.refresh(registro)
    return _saida(registro)


@router.get(
    ROTA,
    response_model=AliquotaIbsCbsOut,
    summary="Alíquotas de IBS/CBS informadas pelo tenant para o ano",
    responses={404: {"description": "ALIQUOTA_INFORMADA_NAO_ENCONTRADA"}},
)
async def obter(
    ano: int = Ano,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> AliquotaIbsCbsOut:
    registro = await aliquotas.obter(db, tenant.id, ano)
    if registro is None:
        raise _ausente(AliquotaInformadaAusente(ano))
    return _saida(registro)


@router.delete(
    ROTA,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Apaga as alíquotas de IBS/CBS informadas para o ano",
    description=(
        "Apuração já consolidada não muda; reconsolidar sem alíquota deixa a competência pendente "
        "(ALIQUOTA_REFERENCIA_AUSENTE)."
    ),
    responses={404: {"description": "ALIQUOTA_INFORMADA_NAO_ENCONTRADA"}},
)
async def remover(
    ano: int = Ano,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> None:
    try:
        registro = await aliquotas.remover(db, tenant.id, ano)
    except AliquotaInformadaAusente as exc:
        raise _ausente(exc) from exc
    await auditoria.registrar(
        db,
        acao=f"{RECURSO}.remover",
        recurso_tipo=RECURSO,
        recurso_id=str(ano),
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado="removido",
        detalhe=_detalhe(registro),
    )
    await db.commit()
