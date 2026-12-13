"""Dependências HTTP: sessão de banco, tenant autenticado e acesso administrativo.

Autenticação por API key no header `X-API-Key`. O tenant resolvido é a **única**
fonte de `tenant_id` usada pelas rotas — nenhuma rota aceita `tenant_id` vindo do
corpo ou da query, porque isso permitiria a um tenant operar sobre outro.
"""

from __future__ import annotations

import logging
import re

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_auth import exigir_admin_bootstrap
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.tenants import service as tenant_service
from app.tenants.service import (
    CredencialExpirada,
    CredencialInvalida,
    CredencialRevogada,
    TenantSuspenso,
)

logger = logging.getLogger(__name__)

HTTP_401 = 401
HTTP_403 = 403
HTTP_503 = 503

#: Métodos que só leem. Tudo o mais é tratado como escrita.
METODOS_DE_LEITURA = frozenset({"GET", "HEAD", "OPTIONS"})
#: Escritas que aceitam, além de `emissao`, um escopo mais estreito (ONB-074): uma chave só de `eventos`
#: pede cancelamento e carta de correção sem poder emitir; uma só de `recebidos` manifesta e busca DF-e.
ESCOPOS_ALTERNATIVOS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^/v2/[^/]+/documentos/[^/]+/eventos(/.*)?$"), "eventos"),
    (re.compile(r"^/v1/nfe/[^/]+/manifestar$"), "recebidos"),
    (re.compile(r"^/v1/nfe/dfe/consultar$"), "recebidos"),
    (re.compile(r"^/v2/recebidos/sincronizar$"), "recebidos"),
    (re.compile(r"^/v2/recebidos/[^/]+/manifestacao$"), "recebidos"),
)


def _exigir_escopo(tenant: Tenant, metodo: str, caminho: str = "") -> None:
    """Aplica o escopo da chave ao método HTTP (§75).

    Regra: `GET`/`HEAD`/`OPTIONS` exigem `leitura`; o resto exige `emissao`. É grosseiro de
    propósito — escopo por rota exigiria anotar 60 handlers e manter essa anotação sincronizada, e o
    ganho sobre leitura/escrita não paga o risco de uma rota esquecida ficar sem exigência.

    **`api_key_escopos = None` significa sem restrição.** É o que mantém as chaves já emitidas
    funcionando: tratar ausência como "nenhum escopo" transformaria a migração em negação de acesso
    geral.
    """
    escopos = tenant.api_key_escopos
    if escopos is None:
        return
    exigido = "leitura" if metodo.upper() in METODOS_DE_LEITURA else "emissao"
    if exigido == "emissao":
        alternativo = next((e for padrao, e in ESCOPOS_ALTERNATIVOS if padrao.match(caminho)), None)
        if alternativo is not None and alternativo in escopos:
            return
    if exigido not in escopos:
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe=(
                f"a chave não tem o escopo `{exigido}`. "
                f"Escopos desta chave: {', '.join(sorted(escopos)) or 'nenhum'}"
            ),
            escopo_exigido=exigido,
            escopos=sorted(escopos),
        )


def registrar_tenant_autenticado(request: Request, tenant: Tenant) -> None:
    """Guarda o tenant já autenticado na requisição, para dependências que não autenticam por conta própria."""
    request.state.tenant_autenticado = tenant


def tenant_autenticado(request: Request) -> Tenant:
    """Tenant que **a rota** já autenticou (API key ou token), sem declarar header nenhum.

    Existe para a dependência de transporte: ela precisa do tenant para abrir o certificado, mas não pode
    escolher o esquema de autenticação — umas rotas usam `tenant_atual` (API key), outras `sujeito_atual`
    (token ou API key). Autenticar de novo aqui exigiria declarar os headers de um dos dois e quebraria o
    outro (e o contrato OpenAPI). A rota autentica primeiro; isto só lê o resultado.

    Sem tenant registrado é erro de programação (dependência declarada antes da autenticação), não do
    cliente: falha fechada, sem abrir certificado de ninguém.
    """
    tenant = getattr(request.state, "tenant_autenticado", None)
    if not isinstance(tenant, Tenant):
        raise RuntimeError("transporte pedido antes da autenticação da rota")
    return tenant


async def tenant_atual(
    request: Request,
    x_api_key: str | None = Header(
        default=None, alias="X-API-Key", description="API key do tenant"
    ),
    db: AsyncSession = Depends(get_session),
) -> Tenant:
    """Resolve o tenant dono da API key ou interrompe com 401/403/403 de escopo."""
    if not x_api_key:
        raise HTTPException(
            status_code=HTTP_401,
            detail="header X-API-Key ausente — ver docs/integrations/README.md",
            headers={"WWW-Authenticate": "ApiKey"},
        )
    try:
        tenant = await tenant_service.autenticar(db, x_api_key)
        _exigir_escopo(tenant, request.method, request.url.path)
        registrar_tenant_autenticado(request, tenant)
        return tenant
    except CredencialInvalida as exc:
        raise HTTPException(
            status_code=HTTP_401,
            detail="credencial inválida — ver docs/integrations/README.md",
            headers={"WWW-Authenticate": "ApiKey"},
        ) from exc
    except TenantSuspenso as exc:
        raise HTTPException(status_code=HTTP_403, detail="conta suspensa") from exc
    except CredencialRevogada as exc:
        # O portador da chave precisa saber que ela foi revogada: sem isso ele insiste em retry
        # eterno com credencial morta. Não é pista para quem sonda — quem tem a chave já a tem.
        raise HTTPException(
            status_code=HTTP_401,
            detail="credencial revogada; emita outra antes de continuar",
            headers={"WWW-Authenticate": "ApiKey"},
        ) from exc
    except CredencialExpirada as exc:
        raise HTTPException(
            status_code=HTTP_401,
            detail="credencial expirada; rotacione para obter outra",
            headers={"WWW-Authenticate": "ApiKey"},
        ) from exc


async def exigir_admin(
    x_admin_token: str | None = Header(
        default=None, alias="X-Admin-Token", description="Token administrativo"
    ),
    settings: Settings = Depends(get_settings),
) -> None:
    """Compatibilidade: as rotas de bootstrap continuam usando este nome.

    A regra vive em `app/api/admin_auth.py` (ADR-013): token configurado manda; sem token, só passa com
    `ADMIN_BOOTSTRAP_ABERTO=true`; sem nenhum dos dois, **404 em qualquer ambiente**.
    """
    exigir_admin_bootstrap(x_admin_token=x_admin_token, settings=settings)
