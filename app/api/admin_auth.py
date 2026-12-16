"""Autenticação administrativa — substitui a ADR-0001 (token estático e porta aberta em dev).

O problema que este módulo fecha: em desenvolvimento, sem `ADMIN_API_TOKEN`, o `POST /v1/tenants` ficava **aberto e
silencioso** (só um log de aviso). Quem subisse um ambiente fora de `production` sem a variável ganhava criação de
empresa por qualquer um. Aviso em log não é controle.

Agora existem **três** caminhos, todos explícitos:

1. **Chave de admin** (`X-Admin-Key`): operação de plataforma. Desligada por padrão; desligada responde **404** — não
   403 — para não revelar que a rota existe.
2. **Token de bootstrap** (`X-Admin-Token`): só para criar a primeira empresa, comparado em tempo constante.
3. **Aberto por flag** (`ADMIN_BOOTSTRAP_ABERTO=true`): desenvolvimento. Precisa ser **escrito** no ambiente; o padrão é
   fechado, e cada uso emite aviso no log. Os testes ligam a flag no `conftest` — de propósito, e visível.

Sem nenhum dos três, a resposta é **404 em qualquer ambiente**. Não existe mais "fora de produção, passa".

Em **produção** (E9), a chave estática e a flag saem do caminho: a aplicação recusa subir com `ADMIN_API_KEY` ou
`ADMIN_BOOTSTRAP_ABERTO=true` (`validar_ambiente_de_execucao`), a flag é ignorada na requisição e a administração da
plataforma passa pela identidade com `SUPER_ADMIN` (`app.api.admin_operador`). Ver `docs/SEGURANCA/admin-producao.md`.
"""

from __future__ import annotations

import logging
import secrets
from typing import Annotated

from fastapi import Depends, Header, HTTPException
from fastapi import status as http_status

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

#: Caminhos de autorização, para log e auditoria.
CAMINHO_CHAVE_ADMIN = "chave_admin"
CAMINHO_TOKEN_BOOTSTRAP = "token_bootstrap"
CAMINHO_ABERTO_EXPLICITO = "aberto_por_flag"

NAO_ENCONTRADO = HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="not found")


def _comparar(informado: str | None, esperado: str) -> bool:
    """Comparação em tempo constante. `==` vaza o tamanho do prefixo correto pelo tempo."""
    if not informado or not esperado:
        return False
    return secrets.compare_digest(informado, esperado)


def exigir_chave_admin(
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
    settings: Annotated[Settings, Depends(get_settings)] = None,  # type: ignore[assignment]
) -> None:
    """Autoriza operação de plataforma (ex.: replay de DLQ).

    Desligado (`ADMIN_HABILITADO=false` ou sem `ADMIN_API_KEY`) responde 404: a rota não deve existir para quem não
    a conhece. Chave errada responde **401** — aí a existência já é conhecida, e esconder seria teatro.
    """
    if not settings.admin_habilitado or not settings.admin_api_key:
        raise NAO_ENCONTRADO
    if not _comparar(x_admin_key, settings.admin_api_key):
        logger.warning("admin_chave_invalida")
        raise HTTPException(
            status_code=http_status.HTTP_401_UNAUTHORIZED,
            detail="chave de admin inválida",
            headers={"WWW-Authenticate": "X-Admin-Key"},
        )
    logger.info("admin_autorizado caminho=%s", CAMINHO_CHAVE_ADMIN)


def exigir_admin_bootstrap(
    x_admin_token: Annotated[str | None, Header(alias="X-Admin-Token")] = None,
    settings: Annotated[Settings, Depends(get_settings)] = None,  # type: ignore[assignment]
) -> None:
    """Autoriza as rotas de bootstrap (`/v1/tenants`): token, ou flag explícita de desenvolvimento.

    Ordem: token configurado **manda**; a flag só vale quando não há token. Isso evita que um ambiente com token
    configurado aceite requisição sem token porque alguém deixou a flag ligada.
    """
    esperado = settings.admin_api_token.strip()
    if esperado:
        if not _comparar(x_admin_token, esperado):
            logger.warning("bootstrap_token_invalido")
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail="token administrativo inválido",
                headers={"WWW-Authenticate": "X-Admin-Token"},
            )
        logger.info("admin_autorizado caminho=%s", CAMINHO_TOKEN_BOOTSTRAP)
        return

    # Em produção a flag não abre nada (e a aplicação nem sobe com ela: `validar_ambiente_de_execucao`).
    if settings.admin_bootstrap_aberto and not settings.is_production:
        logger.warning(
            "bootstrap_aberto_por_flag ambiente=%s aviso=%s",
            settings.environment,
            "ADMIN_BOOTSTRAP_ABERTO=true: qualquer um cria empresa neste ambiente",
        )
        return

    # Sem token e sem flag: a rota não existe. Em produção isso já acontecia (503); agora é uniforme e não
    # depende de `environment` para decidir segurança.
    raise NAO_ENCONTRADO


__all__ = [
    "CAMINHO_ABERTO_EXPLICITO",
    "CAMINHO_CHAVE_ADMIN",
    "CAMINHO_TOKEN_BOOTSTRAP",
    "NAO_ENCONTRADO",
    "exigir_admin_bootstrap",
    "exigir_chave_admin",
]
