"""Chaves adicionais da empresa: o que a rota do consumidor dono e a da plataforma têm em comum.

Quem pode pedir é conferido na rota, antes. A plataforma usa `/v1/admin/tenants/{tenant_id}/chaves`; o consumidor
dono, `/v1/consumidor/tenants/{tenant_id}/chaves` (`app.api.v1.consumidores`).
"""

# B008: `Depends(...)` em default é o idioma do FastAPI.

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_operador import exigir_operador_da_plataforma
from app.api.deps import resposta_com_segredo
from app.consumidores.origem import PLATAFORMA
from app.consumidores.schemas import (
    ChaveAdicionalCriadaOut,
    ChaveAdicionalIn,
    ChaveAdicionalOut,
    ChavePrincipalOut,
    ChavesDaEmpresaOut,
)
from app.db.empresa_travada import Reconferir
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.tenants import chaves
from app.tenants.service import limitar_a_credencial

router = APIRouter(prefix="/admin/tenants/{tenant_id}/chaves", tags=["admin"])


async def listar(db: AsyncSession, tenant: Tenant) -> ChavesDaEmpresaOut:
    return ChavesDaEmpresaOut(
        principal=ChavePrincipalOut(
            prefixo=tenant.api_key_prefix,
            escopos=tenant.api_key_escopos,
            expira_em=tenant.api_key_expira_em,
            revogada_em=tenant.api_key_revogada_em,
        ),
        adicionais=[
            ChaveAdicionalOut.model_validate(c) for c in await chaves.listar(db, tenant.id)
        ],
        registro_pendente=tenant.revogacoes_a_registrar is not None,
    )


async def criar(
    db: AsyncSession,
    tenant: Tenant,
    dados: ChaveAdicionalIn,
    *,
    ator: str,
    expira_da_credencial: datetime | None,
    origem: str,
    reconferir: Reconferir | None = None,
) -> ChaveAdicionalCriadaOut:
    pedido = (
        datetime.now(UTC) + timedelta(days=dados.dias_validade) if dados.dias_validade else None
    )
    chave, valor = await chaves.criar(
        db,
        tenant.id,
        nome=dados.nome,
        escopos=dados.escopos,
        expira_em=limitar_a_credencial(None, expira_da_credencial, escopos=(), expira_em=pedido),
        ator=ator,
        origem=origem,
        reconferir=reconferir,
    )
    await db.commit()
    return ChaveAdicionalCriadaOut(
        **ChaveAdicionalOut.model_validate(chave).model_dump(), api_key=valor
    )


async def revogar(
    db: AsyncSession,
    tenant: Tenant,
    chave_id: uuid.UUID,
    *,
    ator: str,
    reconferir: Reconferir | None = None,
) -> ChaveAdicionalOut:
    try:
        chave = await chaves.revogar(db, tenant.id, chave_id, ator=ator, reconferir=reconferir)
    except chaves.ChaveNaoEncontrada as exc:
        raise HTTPException(status_code=404, detail="chave não encontrada") from exc
    await db.commit()
    return ChaveAdicionalOut.model_validate(chave)


async def _qualquer_tenant(tenant_id: uuid.UUID, db: AsyncSession = Depends(get_session)) -> Tenant:
    tenant = await db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="tenant não encontrado")
    return tenant


@router.get(
    "",
    response_model=ChavesDaEmpresaOut,
    summary="Chaves de um tenant, sem segredo (operação de plataforma)",
)
async def listar_pela_plataforma(
    _ator: str = Depends(exigir_operador_da_plataforma),
    tenant: Tenant = Depends(_qualquer_tenant),
    db: AsyncSession = Depends(get_session),
) -> ChavesDaEmpresaOut:
    return await listar(db, tenant)


@router.post(
    "",
    response_model=ChaveAdicionalCriadaOut,
    status_code=status.HTTP_201_CREATED,
    summary="Cria uma chave adicional para um tenant (operação de plataforma)",
    dependencies=[Depends(resposta_com_segredo)],
)
async def criar_pela_plataforma(
    dados: ChaveAdicionalIn,
    ator: str = Depends(exigir_operador_da_plataforma),
    tenant: Tenant = Depends(_qualquer_tenant),
    db: AsyncSession = Depends(get_session),
) -> ChaveAdicionalCriadaOut:
    return await criar(db, tenant, dados, ator=ator, expira_da_credencial=None, origem=PLATAFORMA)


@router.delete(
    "/{chave_id}",
    response_model=ChaveAdicionalOut,
    summary="Revoga uma chave adicional de um tenant (operação de plataforma)",
)
async def revogar_pela_plataforma(
    chave_id: uuid.UUID,
    ator: str = Depends(exigir_operador_da_plataforma),
    tenant: Tenant = Depends(_qualquer_tenant),
    db: AsyncSession = Depends(get_session),
) -> ChaveAdicionalOut:
    return await revogar(db, tenant, chave_id, ator=ator)
