"""Regras gatilho → condição → ação da empresa (`/v1/me/regras-documento`, V7 §10.2).

Configuração do tenant, sem editor visual: a lista inteira é gravada de uma vez (PUT), em ordem, e a primeira
regra do gatilho cujas condições casam decide o documento da venda (`POST /v2/vendas`). Está sob `/v1/me`: só a
chave do dono grava ou lê; a credencial de vínculo opera vendas, mas não muda as regras do tenant.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.contrato_v2.pedido import hash_canonico
from app.contrato_v2.vendas import RegraIn, RegrasIn
from app.core import auditoria
from app.core.idempotencia import travar
from app.db.models.tenant import Tenant
from app.db.models.vendas import RegrasDocumento
from app.db.session import get_session

router = APIRouter(tags=["vendas"])

ROTA = "/me/regras-documento"


class RegrasOut(BaseModel):
    versao: int
    regras: list[RegraIn]
    atualizado_em: datetime | None = None


async def regras_do_tenant(db: AsyncSession, tenant: Tenant) -> RegrasDocumento | None:
    return await db.scalar(select(RegrasDocumento).where(RegrasDocumento.tenant_id == tenant.id))


def _saida(registro: RegrasDocumento | None) -> RegrasOut:
    if registro is None:
        return RegrasOut(versao=0, regras=[])
    regras: list[Any] = registro.regras
    return RegrasOut(versao=registro.versao, regras=regras, atualizado_em=registro.updated_at)


@router.put(
    ROTA,
    response_model=RegrasOut,
    summary="Grava a lista de regras gatilho → condição → ação (substitui a anterior)",
    responses={422: {"description": "Regra com campo, operador ou valor incoerente"}},
)
async def gravar_regras(
    dados: RegrasIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> RegrasOut:
    # Trava antes de ler: duas gravações simultâneas (inclusive a primeira) não perdem versão.
    await travar(db, tenant.id, "regras-documento")
    registro = await regras_do_tenant(db, tenant)
    if registro is None:
        registro = RegrasDocumento(tenant_id=tenant.id, versao=0)
        db.add(registro)
    anterior = registro.versao
    registro.versao += 1
    registro.regras = [regra.model_dump(mode="json") for regra in dados.regras]
    # Trilha: de qual versão para qual, quantas regras e o sha256 do conteúdo canônico (as regras não têm dado
    # pessoal, mas o detalhe da auditoria é lista fechada; o hash prova qual conteúdo foi gravado).
    resumo = hash_canonico({"regras": registro.regras})
    await auditoria.registrar(
        db,
        acao="regras_documento.gravar",
        recurso_tipo="regras_documento",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=f"v{anterior}->v{registro.versao}",
        resultado=f"{len(registro.regras)} regras sha256:{resumo[:16]}",
    )
    await db.commit()
    await db.refresh(registro)
    return _saida(registro)


@router.get(ROTA, response_model=RegrasOut, summary="Regras de documento do tenant, em ordem")
async def ler_regras(
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> RegrasOut:
    return _saida(await regras_do_tenant(db, tenant))


__all__ = ["regras_do_tenant", "router"]
