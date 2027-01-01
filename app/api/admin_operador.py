"""Administração da plataforma pela identidade (RBAC), com a chave estática fora do caminho produtivo (E9).

Os portões, todos dependências de rota:

- :func:`exigir_operador_da_plataforma` — rotas `/v1/admin/...` (DLQ, revogar chave, produção, consumidores).
  `Authorization: Bearer <token>` de pessoa com `SUPER_ADMIN` ativo passa em qualquer ambiente. A `X-Admin-Key`
  estática (`ADMIN_API_KEY`) só vale **fora de produção** (desenvolvimento, teste, homologação própria); em produção
  ela não é lida, e a aplicação nem sobe com ela configurada (`validar_ambiente_de_execucao`).
- :func:`exigir_bootstrap_ou_operador` — `POST/GET /v1/tenants`. O mesmo `SUPER_ADMIN` passa; sem token de
  identidade, vale a regra de bootstrap de `app.api.admin_auth` (token `X-Admin-Token` para a primeira empresa, ou a
  flag de desenvolvimento, que produção recusa no arranque e na requisição).

- :func:`exigir_operador_ou_servico` — as poucas rotas que a chave de serviço (`nbs_...` em `X-Admin-Key`, `app.servicos`)
  também abre, em qualquer ambiente e sem MFA. Devolve :class:`Operador`, e a rota limita o que ela pode pelo `servico_id`.
  **Em todo outro portão ela é recusada como rota inexistente:** rota nova de plataforma nasce fechada para ela.
- :func:`exigir_super_admin` — administração das próprias chaves de serviço: só pessoa, nem a chave estática passa.

`admin_habilitado=false` continua escondendo as rotas de plataforma (404) — inclusive para o `SUPER_ADMIN`, também
em `/v1/tenants`: ligar a superfície administrativa é decisão de configuração, não de quem chama. O `X-Admin-Token`
da primeira empresa segue a regra de bootstrap, que não depende dessa chave.

Toda rota de plataforma grava ou lê dado de outras empresas: o `SUPER_ADMIN` precisa de **MFA recente**
(ADR-014), na janela `ADMIN_MFA_JANELA_MINUTOS` (padrão 15). Sem a evidência, 403 `ESCOPO_INSUFICIENTE`, como em
`app.rbac.deps.exigir_permissao`.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, NoReturn

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_auth import NAO_ENCONTRADO, exigir_admin_bootstrap, exigir_chave_admin
from app.consumidores import cota, origem
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.middleware_ratelimit import chave_do_ip
from app.core.ratelimit import Limitador
from app.core.security import PREFIXO_CHAVE_SERVICO
from app.db.empresa_travada import Reconferir
from app.db.models.servico import ChaveDeServico
from app.db.session import get_session
from app.rbac.autorizacao import exige_mfa_recente
from app.servicos import service as servicos

logger = logging.getLogger(__name__)

#: Caminho de autorização para log e auditoria.
CAMINHO_RBAC = "rbac_super_admin"
#: O ator na trilha quando a credencial não diz quem é a pessoa: a chave estática, o token de bootstrap e a flag. Também é o que
#: toda ação administrativa gravava antes de 27/12/2026, inclusive a de pessoa identificada.
ATOR_SEM_PESSOA = "admin"


#: O ator na trilha de chave de serviço que não se reconhece. O que foi digitado não vai para lá: pode ser outro segredo.
SERVICO_DESCONHECIDO = "servico"
#: A resposta de caminho que não existe, igual à do roteador.
CAMINHO_INEXISTENTE = "Not Found"


async def _nada_a_reconferir() -> None:
    """A pessoa foi conferida na entrada, e não há credencial dela para travar."""


@dataclass(frozen=True, slots=True)
class Operador:
    """Quem administra consumidores e empresas: a plataforma (`servico_id` nulo, sem limite de alcance) ou um serviço."""

    ator: str
    #: Quem recebe a reposição de uma criação idempotente: o operador ou esta chave de serviço, e não a outra do mesmo serviço.
    pedida_por: str
    origem: str = origem.PLATAFORMA
    servico_id: uuid.UUID | None = None
    #: A rota chama logo antes de gravar, com as outras linhas já travadas.
    reconferir: Reconferir = _nada_a_reconferir


def _traz_chave_de_servico(authorization: str | None, x_admin_key: str | None) -> bool:
    """Com token de pessoa no pedido, é a pessoa que pede."""
    return (
        x_admin_key is not None
        and x_admin_key.startswith(PREFIXO_CHAVE_SERVICO)
        and not (authorization or "").lower().startswith("bearer ")
    )


async def _registrar_recusa(
    request: Request, db: AsyncSession, chave: ChaveDeServico | None, motivo: str
) -> None:
    """Em transação própria: a do pedido é desfeita, e a recusa fica."""
    await db.rollback()
    await auditoria.registrar_a_parte(
        db,
        acao="servico.recusa",
        recurso_tipo="chave_servico",
        recurso_id=str(chave.id) if chave else None,
        ator=chave.prefixo if chave else SERVICO_DESCONHECIDO,
        resultado="recusada",
        detalhe={
            "motivo": motivo,
            "rota": request.scope["endpoint"].__name__,
            "servico": str(chave.servico_id) if chave else None,
        },
    )


def _credencial_invalida() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="credencial inválida",
        headers={"WWW-Authenticate": "X-Admin-Key"},
    )


async def _recusar_credencial(
    request: Request, db: AsyncSession, settings: Settings, exc: servicos.ChaveRecusada
) -> NoReturn:
    """Mesma resposta para todo motivo. Passado o limite do endereço, 429 e nenhuma linha na trilha."""
    logger.warning("chave_servico_recusada motivo=%s", exc.motivo)
    resultado = await Limitador(
        cota.ARMAZENAMENTO,
        limite=settings.admin_servico_recusas_por_minuto,
        janela_s=cota.JANELA_S,
        prefixo="servico-recusa:",
        falha_fechada=settings.rate_limit_fail_closed,
    ).verificar(chave_do_ip(request))
    if not resultado.permitido:
        raise cota.LimiteDoConsumidor(resultado, alcance="endereço com chave de serviço recusada")
    await _registrar_recusa(request, db, exc.chave, exc.motivo)
    raise _credencial_invalida() from exc


async def _autenticar_servico(
    request: Request, db: AsyncSession, settings: Settings, valor: str
) -> ChaveDeServico:
    try:
        chave = await servicos.autenticar(db, valor)
        if not settings.servico_aceito_de(request.client.host if request.client else None):
            raise servicos.ChaveRecusada("origem", chave)
    except servicos.ChaveRecusada as exc:
        await _recusar_credencial(request, db, settings, exc)
    request.state.servico_id = chave.servico_id
    resultado = await Limitador(
        cota.ARMAZENAMENTO,
        limite=settings.admin_servico_por_minuto,
        janela_s=cota.JANELA_S,
        prefixo="servico:",
        falha_fechada=settings.rate_limit_fail_closed,
    ).verificar(str(chave.id))
    request.state.cabecalhos_limite = resultado.cabecalhos()
    if not resultado.permitido:
        logger.warning("chave_servico_no_limite chave=%s", chave.prefixo)
        raise cota.LimiteDoConsumidor(resultado, alcance="chave de serviço")
    logger.info("admin_autorizado caminho=chave_servico chave=%s", chave.prefixo)
    return chave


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


async def esconder_do_servico(
    request: Request,
    authorization: Annotated[
        str | None, Header(alias="Authorization", include_in_schema=False)
    ] = None,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key", include_in_schema=False)] = None,
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> None:
    """Para a chave de serviço, a rota não existe. Os demais portões chamam; rota `/v1/admin` sem nenhum deles a declara."""
    if x_admin_key is None or not _traz_chave_de_servico(authorization, x_admin_key):
        return
    if not settings.admin_habilitado:
        raise NAO_ENCONTRADO
    chave = await _autenticar_servico(request, db, settings, x_admin_key)
    await _registrar_recusa(request, db, chave, "rota")
    raise HTTPException(status_code=404, detail=CAMINHO_INEXISTENTE)


async def exigir_operador_da_plataforma(
    request: Request,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> str:
    """Operação de plataforma: `SUPER_ADMIN` pelo token; a chave estática só fora de produção.

    Devolve o ator para a trilha: `usuario:<id>` da pessoa, ou `ATOR_SEM_PESSOA` com a chave estática. A chave de serviço não
    passa daqui: o que ela abre pede `exigir_operador_ou_servico`.
    """
    if not settings.admin_habilitado:
        raise NAO_ENCONTRADO
    await esconder_do_servico(request, authorization, x_admin_key, db, settings)
    if authorization is not None and authorization.lower().startswith("bearer "):
        return await _exigir_super_admin(request, authorization, db, settings)
    if settings.is_production:
        # A chave estática não é caminho produtivo: nem é lida. Sem token de identidade, a rota não existe.
        raise NAO_ENCONTRADO
    exigir_chave_admin(x_admin_key=x_admin_key, settings=settings)
    return ATOR_SEM_PESSOA


async def exigir_operador_ou_servico(
    request: Request,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> AsyncGenerator[Operador, None]:
    """A plataforma, como em `exigir_operador_da_plataforma`, ou um serviço. A recusa da rota ao serviço vai para a trilha."""
    if (
        not settings.admin_habilitado
        or x_admin_key is None
        or not _traz_chave_de_servico(authorization, x_admin_key)
    ):
        ator = await exigir_operador_da_plataforma(
            request, authorization=authorization, x_admin_key=x_admin_key, db=db, settings=settings
        )
        yield Operador(ator=ator, pedida_por=ator)
        return

    valor = x_admin_key
    chave = await _autenticar_servico(request, db, settings, valor)

    async def reconferir() -> None:
        try:
            await servicos.autenticar(db, valor, travar=True)
        except servicos.ChaveRecusada as exc:
            logger.warning("chave_servico_recusada motivo=%s durante=pedido", exc.motivo)
            raise _credencial_invalida() from exc

    try:
        yield Operador(
            ator=chave.prefixo,
            pedida_por=str(chave.id),
            origem=origem.do_servico(chave.id),
            servico_id=chave.servico_id,
            reconferir=reconferir,
        )
    except ErroDeCliente as exc:
        await _registrar_recusa(request, db, chave, exc.codigo.value)
        raise
    except HTTPException as exc:
        await _registrar_recusa(request, db, chave, str(exc.status_code))
        raise


async def exigir_super_admin(
    request: Request,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> str:
    """Só pessoa `SUPER_ADMIN` com MFA recente, em qualquer ambiente. A chave estática, onde vale, recebe 403."""
    ator = await exigir_operador_da_plataforma(
        request, authorization=authorization, x_admin_key=x_admin_key, db=db, settings=settings
    )
    if ator == ATOR_SEM_PESSOA:
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe="só pessoa com SUPER_ADMIN e autenticação forte recente administra chave de serviço",
        )
    return ator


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
    "Operador",
    "esconder_do_servico",
    "exigir_bootstrap_ou_operador",
    "exigir_operador_da_plataforma",
    "exigir_operador_ou_servico",
    "exigir_super_admin",
]
