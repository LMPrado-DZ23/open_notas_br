"""Identidade e permissões: quem sou eu, o que posso, e o catálogo.

Rotas de introspecção para os **painéis master dos DZ23** — o motor não tem tela (ADR-015), então o consumidor
descobre por API quem é o usuário, quais permissões ele tem e quais papéis existem.

`GET /v1/eu` aceita **Bearer token** ou **X-API-Key** (serviço). É a rota que prova, de ponta a ponta, que a
identidade vem do token e não de header do frontend.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.api.admin_operador import esconder_do_servico
from app.rbac.autorizacao import pode
from app.rbac.deps import Sujeito, exigir_permissao, sujeito_atual
from app.rbac.permissoes import PAPEIS, Permissao

router = APIRouter(tags=["identidade"])


class PapelOut(BaseModel):
    nome: str
    descricao: str
    atravessa_tenants: bool
    permissoes: list[str]


class IdentidadeOut(BaseModel):
    """Quem o motor reconhece. `origem` diz se veio de token ou de credencial de serviço."""

    sujeito: str
    tenant: str
    origem: str
    servico: str | None = None
    papeis: list[str]
    permissoes: list[str]
    mfa_em: str | None = None
    expira_em: str | None = None


class CatalogoOut(BaseModel):
    permissoes: list[str]
    papeis: list[PapelOut]


@router.get("/eu", response_model=IdentidadeOut, summary="Quem sou eu, com papéis e permissões")
async def quem_sou_eu(sujeito: Sujeito = Depends(sujeito_atual)) -> IdentidadeOut:
    contexto = sujeito.contexto
    from datetime import UTC, datetime

    papeis = sorted(contexto.papeis_ativos(datetime.now(UTC)))
    return IdentidadeOut(
        sujeito=contexto.usuario_id,
        tenant=contexto.tenant_id,
        origem="servico" if contexto.servico else "token",
        servico=contexto.servico,
        papeis=papeis,
        permissoes=sorted(item.value for item in contexto.permissoes_em(datetime.now(UTC))),
        mfa_em=sujeito.identidade.mfa_em.isoformat()
        if sujeito.identidade and sujeito.identidade.mfa_em
        else None,
        expira_em=(
            sujeito.identidade.expira_em.isoformat()
            if sujeito.identidade and sujeito.identidade.expira_em
            else None
        ),
    )


@router.get(
    "/admin/permissoes",
    dependencies=[Depends(esconder_do_servico)],
    response_model=CatalogoOut,
    summary="Catálogo de permissões e papéis (para os painéis master)",
)
async def catalogo(
    sujeito: Sujeito = Depends(exigir_permissao(Permissao.USUARIO_LER)),
) -> CatalogoOut:
    """Exige `usuario:ler` — quem administra usuários precisa ver o catálogo; `SUPPORT` não."""
    return CatalogoOut(
        permissoes=sorted(item.value for item in Permissao),
        papeis=[
            PapelOut(
                nome=definicao.nome,
                descricao=definicao.descricao,
                atravessa_tenants=definicao.atravessa_tenants,
                permissoes=sorted(item.value for item in definicao.permissoes),
            )
            for definicao in PAPEIS.values()
        ],
    )


@router.get(
    "/admin/tenants-alvo",
    dependencies=[Depends(esconder_do_servico)],
    summary="Confere se a identidade pode agir sobre outro tenant (só SUPER_ADMIN)",
)
async def tenants_alvo(
    tenant_alvo: str,
    sujeito: Sujeito = Depends(sujeito_atual),
) -> dict[str, object]:
    """Nunca retorna dados: só a decisão. Existe para o painel master saber se mostra o seletor de tenant.

    A checagem usa a **mesma** função que as rotas de dados (`pode`), então não há caminho paralelo de autorização.
    """
    permitido = pode(
        sujeito.contexto,
        Permissao.ADMIN_TENANT_LISTAR,
        tenant_id=tenant_alvo,
    )
    return {"tenant_alvo": tenant_alvo, "permitido": permitido}
