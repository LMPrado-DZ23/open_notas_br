"""Com a chave de serviço (`nbs_`), só as rotas de `ROTAS_ABERTAS` existem em `/v1/admin`.

A decisão vem antes do roteador: rota fechada, método trocado e caminho inventado caem na mesma rota, com a mesma resposta, sem ler o
corpo. Rota nova de plataforma nasce fechada, e a aberta ainda precisa de `exigir_operador_ou_servico`.
"""

# B008: `Depends(...)` em default é o idioma do FastAPI.

from __future__ import annotations

import re

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers
from starlette.routing import Match, compile_path, get_route_path
from starlette.types import Scope

from app.api.admin_operador import autenticar_servico, registrar_recusa, traz_chave_de_servico
from app.core.config import Settings, get_settings
from app.db.session import get_session

ROTAS_ABERTAS = frozenset(
    {
        ("POST", "/v1/admin/consumidores"),
        ("PATCH", "/v1/admin/consumidores/{consumidor_id}"),
        ("POST", "/v1/admin/consumidores/{consumidor_id}/credenciais"),
        ("POST", "/v1/admin/consumidores/{consumidor_id}/credenciais/substituir"),
        ("POST", "/v1/admin/tenants/{tenant_id}/chave"),
        ("POST", "/v1/admin/tenants/{tenant_id}/revogar-chave"),
    }
)
#: Pelo começo: o molde `{resto:path}` não aceita quebra de linha.
_ADMINISTRACAO = re.compile("/v1/admin")
_ABERTAS = [(metodo, compile_path(molde)[0]) for metodo, molde in ROTAS_ABERTAS]


class _ForaDaLista(APIRoute):
    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        cabecalhos = Headers(scope=scope)
        if not traz_chave_de_servico(
            cabecalhos.get("Authorization"), cabecalhos.get("X-Admin-Key")
        ):
            return Match.NONE, {}
        caminho = get_route_path(scope)
        # Caminho com caractere de controle não é de rota nenhuma, nem quando a expressão dela o aceitaria.
        if caminho.isprintable() and any(
            scope.get("method") == metodo and molde.match(caminho) for metodo, molde in _ABERTAS
        ):
            return Match.NONE, {}
        return super().matches(scope)


async def fora_da_lista(
    request: Request,
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> None:
    """A resposta do roteador para caminho que não existe, sem os cabeçalhos do limite da chave. A tentativa com chave válida vai para a trilha."""
    if settings.admin_habilitado:
        chave = await autenticar_servico(request, db, settings, request.headers["X-Admin-Key"])
        await registrar_recusa(request, db, chave, "rota")
        del request.state.cabecalhos_limite
    raise HTTPException(status_code=404)


def instalar(app: FastAPI) -> None:
    """Antes das rotas da API. Fora do OpenAPI e sem método declarado: atende a todos."""
    rota = _ForaDaLista(
        "/v1/admin",
        fora_da_lista,
        include_in_schema=False,
        dependency_overrides_provider=app,
    )
    rota.methods = set()
    rota.path_regex = _ADMINISTRACAO
    app.router.routes.append(rota)


__all__ = ["ROTAS_ABERTAS", "instalar"]
