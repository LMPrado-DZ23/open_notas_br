"""Notas recebidas: o que o DF-e trouxe, e o estado do controle de NSU.

O DZ23 precisa mostrar ao usuário **o que chegou** — e precisa saber se há lacuna de NSU antes de dizer que a
lista está completa. Por isso são duas rotas, não uma: a lista sozinha mente por omissão quando o controle diz que
faltam NSUs.

Decisão de contrato: `lacuna` sai como **lista explícita** de NSUs faltantes, não como booleano. Um `true` faria o
integrador procurar quais são; a lista diz exatamente o que pedir com `consNSU`.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe.dfe_repositorio import controle_do_tenant, documentos_do_tenant

router = APIRouter(prefix="/nfe/dfe", tags=["nfe"])

LIMITE_PADRAO = 20
LIMITE_MAXIMO = 100


class DocumentoRecebidoOut(BaseModel):
    nsu: str
    schema_: str = Field(serialization_alias="schema")
    chave: str | None
    recebido_em: datetime
    xml: str = Field(description="XML descomprimido, como veio no docZip")

    model_config = {"populate_by_name": True}


class RecebidosOut(BaseModel):
    total: int
    documentos: list[DocumentoRecebidoOut]


class ControleOut(BaseModel):
    ultimo_nsu: str
    max_nsu: str
    lacunas: list[str] = Field(
        description="NSUs faltantes entre ultimo_nsu e max_nsu — pedir cada um com consNSU"
    )


@router.get(
    "/recebidos",
    response_model=RecebidosOut,
    summary="Documentos fiscais recebidos por distribuição DF-e, do NSU mais recente",
)
async def listar_recebidos(
    limite: int = Query(default=LIMITE_PADRAO, ge=1, le=LIMITE_MAXIMO),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> RecebidosOut:
    documentos = await documentos_do_tenant(db, tenant.id, limite=limite)
    return RecebidosOut(
        total=len(documentos),
        documentos=[
            DocumentoRecebidoOut(
                nsu=documento.nsu,
                schema_=documento.schema,
                chave=documento.chave,
                recebido_em=documento.created_at,
                xml=documento.xml,
            )
            for documento in documentos
        ],
    )


@router.get(
    "/controle",
    response_model=ControleOut,
    summary="Último NSU conhecido e lacunas a fechar antes de dizer que a lista está completa",
)
async def consultar_controle(
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> ControleOut:
    from app.nfe.dfe import lacunas

    controle = await controle_do_tenant(db, tenant.id, persistir=False)
    documentos = await documentos_do_tenant(db, tenant.id, limite=LIMITE_MAXIMO)
    faltando = lacunas(
        recebidos=tuple(documento.nsu for documento in documentos),
        ultimo_nsu=controle.ultimo_nsu,
        max_nsu=controle.max_nsu,
    )
    return ControleOut(
        ultimo_nsu=controle.ultimo_nsu,
        max_nsu=controle.max_nsu,
        lacunas=list(faltando),
    )


__all__ = ["ControleOut", "DocumentoRecebidoOut", "RecebidosOut", "router"]
