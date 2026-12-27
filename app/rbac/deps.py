"""Dependências do RBAC: identidade (token ou API key) e exigência de permissão.

Duas portas, uma decisão:

- **Bearer token** (pessoa): validado em `app/rbac/token.py`; o **tenant vem do token**, nunca de header. O usuário é
  conciliado em `usuarios` por `(tenant, provedor, sujeito)` e os vínculos vêm do banco — o token não é autoridade
  sobre papel.
- **X-API-Key** (serviço): o caminho legado continua valendo (contrato DZ23/Brizu), com escopo de chave. Aqui ele é
  modelado como `ContextoAcesso` de serviço, sem MFA interativo (ADR-015).

`exigir_permissao` é o portão: sem vínculo ativo que cubra a permissão **e** o escopo pedido, é `403` — e a mensagem
não revela qual permissão faltou.

Nada aqui confia em `X-User-Id`/`X-Tenant-Id`: identidade e tenant só saem de token validado ou de API key.
"""

# B008: `Depends(...)` em default é o idioma do FastAPI, não um bug. A supressão é no arquivo, com motivo, em vez de
# espalhar a marca em cada assinatura.
# ruff: noqa: B008

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    consumidor_ativo,
    marcar_consumidor,
    registrar_tenant_autenticado,
    tenant_atual,
)
from app.consumidores.cota import recusar_se_ip_esgotado
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.db.models import Papel, Usuario, UsuarioPapel
from app.db.models.enums import StatusTenant
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.rbac.autorizacao import (
    AcessoNegado,
    ContextoAcesso,
    Vinculo,
    exige_mfa_recente,
    exigir,
)
from app.rbac.permissoes import Permissao
from app.rbac.token import ConfiguracaoProvedor, Identidade, TokenInvalido, validar_token
from app.tenants.service import TenantSuspenso

logger = logging.getLogger(__name__)

HTTP_401 = 401
HTTP_403 = 403


@dataclass(frozen=True, slots=True)
class Sujeito:
    """Quem está chamando, já resolvido: tenant + contexto de autorização."""

    tenant: Tenant | None
    contexto: ContextoAcesso
    identidade: Identidade | None = None

    @property
    def tenant_id(self) -> str:
        return self.contexto.tenant_id

    @property
    def ator(self) -> str:
        """Quem agiu, para a trilha: `usuario:<id>` da pessoa, ou o prefixo da chave de API que o serviço usou."""
        if self.contexto.servico is not None and self.tenant is not None:
            return self.tenant.api_key_prefix
        return f"usuario:{self.contexto.usuario_id}"


def configuracao_do_provedor(settings: Settings) -> ConfiguracaoProvedor:
    """Configuração de validação do token, do ambiente. Sem `issuer`/`audience`, o caminho de token não existe."""
    return ConfiguracaoProvedor(
        emissor=settings.oidc_issuer,
        publico=settings.oidc_audience,
        chave_publica=settings.oidc_chave_publica or None,
        jwks_url=settings.oidc_jwks_url or None,
        tolerancia_s=settings.oidc_tolerancia_s,
        claim_tenant=settings.oidc_claim_tenant,
        acr_mfa=frozenset(v.strip() for v in settings.oidc_acr_mfa.split(",") if v.strip()),
    )


async def _resolver_usuario(sessao: AsyncSession, identidade: Identidade) -> Usuario:
    """Concilia a identidade do provedor em `usuarios` (idempotente)."""
    tenant_uuid = uuid.UUID(identidade.tenant)
    usuario = await sessao.scalar(
        select(Usuario).where(
            Usuario.tenant_id == tenant_uuid,
            Usuario.provedor == identidade.provedor,
            Usuario.sujeito == identidade.sujeito,
        )
    )
    if usuario is None:
        usuario = Usuario(
            tenant_id=tenant_uuid,
            provedor=identidade.provedor,
            sujeito=identidade.sujeito,
            nome=identidade.nome,
            email=identidade.email,
            mfa_verificado_em=identidade.mfa_em,
            mfa_contexto=identidade.mfa_contexto,
        )
        sessao.add(usuario)
    else:
        # Atualiza a evidência de MFA observada e os dados de perfil; **não** mexe em papel.
        usuario.mfa_verificado_em = identidade.mfa_em or usuario.mfa_verificado_em
        if identidade.mfa_contexto is not None:
            # `Mapped[dict]` do SQLAlchemy: o cast preserva o tipo do valor que veio do token.
            usuario.mfa_contexto = dict(identidade.mfa_contexto)
        if identidade.nome:
            usuario.nome = identidade.nome
        if identidade.email:
            usuario.email = identidade.email
    await sessao.flush()
    # Commit: o dado de identidade (perfil, MFA) precisa sobreviver à requisição; sem commit o upsert
    # seria invisível para a próxima sessão.
    await sessao.commit()
    return usuario


async def _vinculos(sessao: AsyncSession, usuario: Usuario) -> tuple[Vinculo, ...]:
    """Papéis ativos do usuário, com escopo. Vínculo vencido continua vindo e é filtrado na decisão."""
    linhas = (
        await sessao.execute(
            select(
                Papel.nome,
                UsuarioPapel.empresa_id,
                UsuarioPapel.estabelecimento_id,
                UsuarioPapel.valido_ate,
            )
            .join(Papel, Papel.id == UsuarioPapel.papel_id)
            .where(UsuarioPapel.usuario_id == usuario.id)
        )
    ).all()
    return tuple(
        Vinculo(
            papel=nome,
            empresa_id=str(empresa) if empresa else None,
            estabelecimento_id=str(estabelecimento) if estabelecimento else None,
            valido_ate=valido_ate,
        )
        for nome, empresa, estabelecimento, valido_ate in linhas
    )


async def sujeito_atual(
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Sujeito:
    """Resolve quem chama: Bearer token (pessoa) ou X-API-Key (serviço). Sem os dois, 401."""
    if authorization and authorization.lower().startswith("bearer "):
        if not settings.oidc_issuer or not settings.oidc_audience:
            # Token de identidade exige provedor configurado; recusar é melhor que aceitar sem conferir.
            raise ErroDeCliente(
                CodigoErro.ESCOPO_INSUFICIENTE,
                detalhe="autenticação por token de identidade não está configurada neste ambiente",
            )
        try:
            identidade = validar_token(
                authorization[7:].strip(), configuracao_do_provedor(settings)
            )
        except TokenInvalido as exc:
            # O motivo vai para o log, não para a resposta: não ensinamos a forjar token.
            logger.warning("token_recusado motivo=%s", exc.motivo)
            # Token recusado conta na cota do IP (o middleware não o contou antes): IP esgotado responde 429.
            recusar_se_ip_esgotado(request)
            raise HTTPException(
                status_code=HTTP_401,
                detail="credencial inválida",
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc

        # Tenant primeiro: token assinado para tenant que não existe é credencial inválida (401), e criar usuário
        # antes disso estouraria a FK — 500 em vez de 401, que é o que o teste pegou.
        try:
            tenant_uuid = uuid.UUID(identidade.tenant)
        except ValueError as exc:
            recusar_se_ip_esgotado(request)
            raise HTTPException(status_code=HTTP_401, detail="credencial inválida") from exc
        tenant = await db.scalar(select(Tenant).where(Tenant.id == tenant_uuid))
        if tenant is None:
            recusar_se_ip_esgotado(request)
            raise HTTPException(status_code=HTTP_401, detail="credencial inválida")

        if tenant.status is not StatusTenant.ATIVO:
            # A mesma recusa da chave de API: suspender a empresa vale para as pessoas também.
            raise HTTPException(status_code=HTTP_403, detail="conta suspensa")

        usuario = await _resolver_usuario(db, identidade)
        if not usuario.ativo:
            raise ErroDeCliente(CodigoErro.ESCOPO_INSUFICIENTE, detalhe="usuário inativo")

        contexto = ContextoAcesso(
            usuario_id=str(usuario.id),
            tenant_id=str(usuario.tenant_id),
            vinculos=await _vinculos(db, usuario),
            mfa_em=identidade.mfa_em,
        )
        registrar_tenant_autenticado(request, tenant)
        # Pessoa age pelo consumidor dono do tenant do token (ADR 0015): trilha e uso atribuídos a ele.
        try:
            consumidor = await consumidor_ativo(db, tenant.consumidor_id)
        except TenantSuspenso as exc:
            raise HTTPException(status_code=HTTP_403, detail="conta suspensa") from exc
        await marcar_consumidor(request, db, consumidor, tenant, settings)
        return Sujeito(tenant=tenant, contexto=contexto, identidade=identidade)

    if x_api_key:
        # Caminho de serviço: contrato DZ23/Brizu preservado. A chave vale como `API_SERVICE`, com escopo próprio —
        # não vira superusuário, e a fronteira de tenant continua valendo.
        tenant = await tenant_atual(request=request, x_api_key=x_api_key, db=db, settings=settings)
        contexto = ContextoAcesso(
            usuario_id=f"servico:{tenant.slug}",
            tenant_id=str(tenant.id),
            vinculos=(Vinculo(papel="API_SERVICE"),),
            servico=tenant.slug,
        )
        return Sujeito(tenant=tenant, contexto=contexto)

    raise HTTPException(
        status_code=HTTP_401,
        detail="informe Authorization: Bearer <token> ou X-API-Key",
        headers={"WWW-Authenticate": "Bearer"},
    )


def exigir_permissao(
    permissao: Permissao, *, mfa_janela_minutos: int | None = None
) -> Callable[..., Awaitable[Sujeito]]:
    """Dependência que exige permissão (e, se pedido, evidência de MFA recente) para a operação.

    `mfa_janela_minutos` só vale para **pessoa**: serviço não faz MFA interativo (ADR-015). Operação crítica de
    pessoa sem evidência recente é recusada com `ESCOPO_INSUFICIENTE` e o motivo no log.
    """

    async def dependencia(sujeito: Sujeito = Depends(sujeito_atual)) -> Sujeito:
        try:
            exigir(sujeito.contexto, permissao, tenant_id=sujeito.contexto.tenant_id)
        except AcessoNegado as exc:
            logger.warning("acesso_negado motivo=%s", exc.motivo)
            raise ErroDeCliente(
                CodigoErro.ESCOPO_INSUFICIENTE,
                detalhe="sem permissão para esta operação",
            ) from exc

        if (
            mfa_janela_minutos is not None
            and sujeito.contexto.servico is None
            and not exige_mfa_recente(sujeito.contexto, janela_minutos=mfa_janela_minutos)
        ):
            logger.warning(
                "mfa_insuficiente usuario=%s permissao=%s",
                sujeito.contexto.usuario_id,
                permissao.value,
            )
            raise ErroDeCliente(
                CodigoErro.ESCOPO_INSUFICIENTE,
                detalhe="operação crítica exige autenticação forte recente",
            )
        return sujeito

    return dependencia


__all__ = [
    "Sujeito",
    "configuracao_do_provedor",
    "exigir_permissao",
    "sujeito_atual",
]
