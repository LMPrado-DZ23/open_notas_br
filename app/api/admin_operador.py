"""Administração da plataforma pela identidade (RBAC), com a chave estática fora do caminho produtivo (E9).

Dois portões, ambos dependências de rota:

- :func:`exigir_operador_da_plataforma` — rotas `/v1/admin/...` (DLQ, revogar chave, produção, consumidores).
  `Authorization: Bearer <token>` de pessoa com `SUPER_ADMIN` ativo passa em qualquer ambiente. A `X-Admin-Key`
  estática (`ADMIN_API_KEY`) só vale **fora de produção** (desenvolvimento, teste, homologação própria); em produção
  ela não é lida, e a aplicação nem sobe com ela configurada (`validar_ambiente_de_execucao`).
- :func:`exigir_bootstrap_ou_operador` — `POST/GET /v1/tenants`. O mesmo `SUPER_ADMIN` passa; sem token de
  identidade, vale a regra de bootstrap de `app.api.admin_auth` (token `X-Admin-Token` para a primeira empresa, ou a
  flag de desenvolvimento, que produção recusa no arranque e na requisição).

`admin_habilitado=false` continua escondendo as rotas de plataforma (404) — inclusive para o `SUPER_ADMIN`, também
em `/v1/tenants`: ligar a superfície administrativa é decisão de configuração, não de quem chama. O `X-Admin-Token`
da primeira empresa segue a regra de bootstrap, que não depende dessa chave.

Toda rota de plataforma grava ou lê dado de outras empresas: o `SUPER_ADMIN` precisa de **MFA recente**
(ADR-014), na janela `ADMIN_MFA_JANELA_MINUTOS` (padrão 15). Sem a evidência, 403 `ESCOPO_INSUFICIENTE`, como em
`app.rbac.deps.exigir_permissao`.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_auth import NAO_ENCONTRADO, exigir_admin_bootstrap, exigir_chave_admin
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.db.session import get_session
from app.rbac.autorizacao import exige_mfa_recente

logger = logging.getLogger(__name__)

#: Caminho de autorização para log e auditoria.
CAMINHO_RBAC = "rbac_super_admin"
#: O ator na trilha quando a credencial não diz quem é a pessoa: a chave estática, o token de bootstrap e a flag. Também é o que
#: toda ação administrativa gravava antes de 27/12/2026, inclusive a de pessoa identificada.
ATOR_SEM_PESSOA = "admin"


async def _exigir_super_admin(
    request: Request, authorization: str, db: AsyncSession, settings: Settings
) -> str:
    from app.rbac.deps import sujeito_atual

    sujeito = await sujeito_atual(
        request=request, authorization=authorization, x_api_key=None, db=db, settings=settings
    )
    if not sujeito.contexto.eh_super_admin(datetime.now(UTC)):
        logger.warning("admin_negado usuario=%s", sujeito.contexto.usuario_id)
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE, detalhe="sem permissão para esta operação"
        )
    if not exige_mfa_recente(sujeito.contexto, janela_minutos=settings.admin_mfa_janela_minutos):
        logger.warning("admin_sem_mfa_recente usuario=%s", sujeito.contexto.usuario_id)
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe="operação crítica exige autenticação forte recente",
        )
    logger.info("admin_autorizado caminho=%s usuario=%s", CAMINHO_RBAC, sujeito.contexto.usuario_id)
    return sujeito.ator


async def exigir_operador_da_plataforma(
    request: Request,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> str:
    """Operação de plataforma: `SUPER_ADMIN` pelo token; a chave estática só fora de produção.

    Devolve o ator para a trilha: `usuario:<id>` da pessoa, ou `ATOR_SEM_PESSOA` com a chave estática.
    """
    if not settings.admin_habilitado:
        raise NAO_ENCONTRADO
    if authorization is not None and authorization.lower().startswith("bearer "):
        return await _exigir_super_admin(request, authorization, db, settings)
    if settings.is_production:
        # A chave estática não é caminho produtivo: nem é lida. Sem token de identidade, a rota não existe.
        raise NAO_ENCONTRADO
    exigir_chave_admin(x_admin_key=x_admin_key, settings=settings)
    return ATOR_SEM_PESSOA


async def exigir_bootstrap_ou_operador(
    request: Request,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_admin_token: Annotated[
        str | None, Header(alias="X-Admin-Token", description="Token administrativo")
    ] = None,
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> str:
    """Criar e listar empresas: `SUPER_ADMIN` pelo token, ou a regra de bootstrap (token ou flag fora de produção).

    Devolve o ator para a trilha, como `exigir_operador_da_plataforma`.
    """
    if authorization is not None and authorization.lower().startswith("bearer "):
        if not settings.admin_habilitado:
            raise NAO_ENCONTRADO
        return await _exigir_super_admin(request, authorization, db, settings)
    exigir_admin_bootstrap(x_admin_token=x_admin_token, settings=settings)
    return ATOR_SEM_PESSOA


__all__ = [
    "ATOR_SEM_PESSOA",
    "CAMINHO_RBAC",
    "exigir_bootstrap_ou_operador",
    "exigir_operador_da_plataforma",
]
