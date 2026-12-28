"""Vínculos do lado do tenant (`/v1/me/vinculos`): o dono dos dados autoriza e revoga outro consumidor (ADR 0015).

Autorizar é ato do **tenant**, com a chave dele — não do consumidor que quer o acesso. É o que torna o vínculo
"explícito, autorizado e auditado" (V7 §10): cada autorização e cada revogação vão para a trilha. A credencial de
vínculo nunca chega aqui (`/v1/me/` é rota só do dono: `app/api/deps.py::ROTAS_SO_DO_DONO`), então um vinculado
não autoriza terceiros nem revoga o vínculo de outro.
"""

# B008: `Depends(...)` em default é o idioma do FastAPI.

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.consumidores import service
from app.consumidores.schemas import VinculoIn, VinculoOut
from app.core import auditoria
from app.db.models.consumidor import VinculoConsumidor
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.tenants.service import CredencialInvalida

HTTP_404 = 404
HTTP_409 = 409

router = APIRouter(prefix="/me/vinculos", tags=["consumidores"])


def _para_o_tenant(vinculo: VinculoConsumidor, slug: str) -> VinculoOut:
    """O id do consumidor só aparece depois que ele emitiu a credencial do vínculo: até lá, a autorização de um
    identificador que existe e a de um que não existe são iguais."""
    saida = VinculoOut.model_validate(vinculo)
    saida.consumidor = slug
    if vinculo.chave_emitida_em is None:
        saida.consumidor_id = None
    return saida


def _detalhe_da_concessao(vinculo: VinculoConsumidor) -> dict[str, object]:
    """O que foi concedido, para a trilha: escopos, prazo e, no acesso delegado, documentos, direções e janela."""
    delegacao = vinculo.delegacao or {}
    return {
        "escopos": ",".join(sorted(vinculo.escopos)),
        "expira_em": vinculo.expira_em.isoformat() if vinculo.expira_em else None,
        "documentos": ",".join(delegacao.get("documentos") or []) or None,
        "direcoes": ",".join(delegacao.get("direcoes") or []) or None,
        "periodo_inicio": delegacao.get("inicio"),
        "periodo_fim": delegacao.get("fim"),
    }


@router.post(
    "",
    response_model=VinculoOut,
    status_code=status.HTTP_201_CREATED,
    summary="Autoriza outro consumidor a operar este tenant (sem duplicar certificado nem numeração)",
    description=(
        "A resposta é a mesma quando o identificador informado não é de nenhum consumidor: a autorização fica gravada e "
        "não dá acesso a ninguém. O acesso está de pé quando `chave_emitida_em` deixa de ser nulo em `GET /v1/me/vinculos`."
    ),
)
async def autorizar_vinculo(
    dados: VinculoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> VinculoOut:
    try:
        vinculo = await service.autorizar_vinculo(
            db,
            tenant,
            consumidor_slug=dados.consumidor,
            escopos=dados.escopos,
            autorizado_por=tenant.api_key_prefix,
            expira_em=dados.expira_em,
            delegacao=dados.delegacao.para_banco() if dados.delegacao else None,
        )
    except service.Conflito as exc:
        raise HTTPException(status_code=HTTP_409, detail=str(exc)) from exc
    except CredencialInvalida as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "ApiKey"},
        ) from exc
    await auditoria.registrar(
        db,
        acao="vinculo.autorizar",
        recurso_tipo="vinculo_consumidor",
        recurso_id=str(vinculo.id),
        tenant_id=tenant.id,
        ator=tenant.api_key_prefix,
        resultado="delegado" if vinculo.delegacao else "autorizado",
        detalhe=_detalhe_da_concessao(vinculo),
    )
    await db.commit()
    return _para_o_tenant(vinculo, dados.consumidor)


@router.get("", response_model=list[VinculoOut], summary="Vínculos deste tenant")
async def listar_vinculos(
    tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> list[VinculoOut]:
    return [
        _para_o_tenant(vinculo, slug)
        for vinculo, slug in await service.listar_vinculos_do_tenant(db, tenant.id)
    ]


@router.delete(
    "/{vinculo_id}",
    response_model=VinculoOut,
    summary="Revoga o vínculo; a credencial do consumidor vinculado deixa de valer na hora",
)
async def revogar_vinculo(
    vinculo_id: uuid.UUID,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> VinculoOut:
    ator = tenant.api_key_prefix
    try:
        vinculo, slug = await service.revogar_vinculo(db, tenant.id, vinculo_id)
    except service.RecursoNaoEncontrado as exc:
        raise HTTPException(status_code=HTTP_404, detail=str(exc)) from exc
    await auditoria.registrar(
        db,
        acao="vinculo.revogar",
        recurso_tipo="vinculo_consumidor",
        recurso_id=str(vinculo.id),
        tenant_id=tenant.id,
        ator=ator,
        resultado="revogado",
        detalhe=_detalhe_da_concessao(vinculo),
    )
    await db.commit()
    return _para_o_tenant(vinculo, slug)
