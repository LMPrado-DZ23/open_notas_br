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
from app.db.empresa_travada import Reconferir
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
    acesso = await _autenticar(request, db, x_api_key)
    if acesso.credencial.primeiro_uso_em is None:
        # Antes da cota e do escopo: a recusada depois daqui também mostra que alguém a tem.
        marcada = await service.marcar_primeiro_uso(db, acesso.credencial)
        await db.commit()
        if not marcada:
            acesso = await _autenticar(request, db, x_api_key)
    await marcar_consumidor(request, db, acesso.consumidor, None, settings)
    return acesso


async def _autenticar(
    request: Request, db: AsyncSession, chave: str, *, travar: bool = False
) -> AcessoConsumidor:
    try:
        return await service.autenticar(db, chave, travar=travar)
    except CredencialInvalida as exc:
        logger.warning("credencial_consumidor_recusada motivo=%s", exc.motivo)
        recusar_se_ip_esgotado(request)
        raise HTTPException(
            status_code=HTTP_401,
            detail="credencial inválida",
            headers={"WWW-Authenticate": "ApiKey"},
        ) from exc


def exigir_escopo_consumidor(
    escopo: EscopoConsumidor,
) -> Callable[..., Awaitable[AcessoConsumidor]]:
    """Dependência que autentica o consumidor **e** exige o escopo da rota."""

    async def dependencia(
        request: Request, acesso: AcessoConsumidor = Depends(consumidor_autenticado)
    ) -> AcessoConsumidor:
        request.state.escopo_do_consumidor = escopo
        _exigir_escopo(acesso, escopo)
        return acesso

    return dependencia


def _exigir_escopo(acesso: AcessoConsumidor, escopo: EscopoConsumidor) -> None:
    escopos = acesso.credencial.escopos
    if escopo not in escopos:
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe=f"a credencial do consumidor não tem o escopo `{escopo}`",
            escopo_exigido=escopo,
            escopos=sorted(escopos),
        )


def reconferencia_do_consumidor(
    request: Request, db: AsyncSession = Depends(get_session)
) -> Reconferir:
    """Para a rota que deixa chave, credencial ou webhook: o que ela chama logo antes de gravar.

    O consumidor e a credencial são travados até o fim da transação, e ela é conferida de novo com as regras da entrada; senão, 401 ou 403. Quem a revoga
    espera: ou a revogação vem antes, e nada fica, ou vem depois, e o que ficou já aparece nas listas quando ela responde.
    A trava vem depois da trava da empresa e antes das chaves, dos vínculos e da trilha (`app/db/empresa_travada.py`).
    """

    async def reconferir() -> None:
        acesso = await _autenticar(request, db, request.headers["X-API-Key"], travar=True)
        _exigir_escopo(acesso, request.state.escopo_do_consumidor)

    return reconferir


__all__ = ["consumidor_autenticado", "exigir_escopo_consumidor", "reconferencia_do_consumidor"]
