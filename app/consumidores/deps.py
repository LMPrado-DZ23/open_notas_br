"""Autenticação da credencial de consumidor e escopo exigido **por rota** (ADR 0015).

A credencial de consumidor (`nbc_...`) vem no mesmo header da chave de tenant (`X-API-Key`), mas as duas nunca se
confundem: a de consumidor só é procurada em `credenciais_consumidor` e só abre `/v1/consumidor`; a de tenant só
é procurada em `tenants`/vínculos e só abre as rotas de tenant. Mandar uma no lugar da outra é `401`.

O escopo é declarado na rota (`exigir_escopo_consumidor("tenants")`), não deduzido do método HTTP: são poucas
rotas, e um escopo esquecido aparece no teste que percorre todas elas.
"""

# B008: `Depends(...)` em default é o idioma do FastAPI.
# ruff: noqa: B008

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import marcar_consumidor
from app.consumidores import service
from app.consumidores.cota import recusar_se_ip_esgotado
from app.consumidores.escopos import EscopoConsumidor
from app.consumidores.service import AcessoConsumidor, CredencialInvalida
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.db.session import get_session

logger = logging.getLogger(__name__)

HTTP_401 = 401


async def consumidor_autenticado(
    request: Request,
    x_api_key: str | None = Header(
        default=None, alias="X-API-Key", description="Credencial do consumidor (`nbc_...`)"
    ),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> AcessoConsumidor:
    """Consumidor dono da credencial, ou 401. O motivo da recusa vai para o log, nunca para a resposta."""
    if not x_api_key:
        raise HTTPException(
            status_code=HTTP_401,
            detail="header X-API-Key ausente",
            headers={"WWW-Authenticate": "ApiKey"},
        )
    try:
        acesso = await service.autenticar(db, x_api_key)
    except CredencialInvalida as exc:
        logger.warning("credencial_consumidor_recusada motivo=%s", exc.motivo)
        recusar_se_ip_esgotado(request)
        raise HTTPException(
            status_code=HTTP_401,
            detail="credencial inválida",
            headers={"WWW-Authenticate": "ApiKey"},
        ) from exc
    await marcar_consumidor(request, db, acesso.consumidor, None, settings)
    return acesso


def exigir_escopo_consumidor(
    escopo: EscopoConsumidor,
) -> Callable[..., Awaitable[AcessoConsumidor]]:
    """Dependência que autentica o consumidor **e** exige o escopo da rota."""

    async def dependencia(
        acesso: AcessoConsumidor = Depends(consumidor_autenticado),
    ) -> AcessoConsumidor:
        escopos = acesso.credencial.escopos
        if escopo not in escopos:
            raise ErroDeCliente(
                CodigoErro.ESCOPO_INSUFICIENTE,
                detalhe=f"a credencial do consumidor não tem o escopo `{escopo}`",
                escopo_exigido=escopo,
                escopos=sorted(escopos),
            )
        return acesso

    return dependencia


__all__ = ["consumidor_autenticado", "exigir_escopo_consumidor"]
