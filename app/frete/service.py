"""Serviço de credencial do Melhor Envio: estado do OAuth, cofre e cliente.

Decisões que valem registro:

- **O `state` é assinado, não sorteado.** Ele carrega o `tenant_id` e um carimbo de
  tempo, assinados com a chave-mestra. Assim o callback sabe a qual loja pertence o
  `code` **sem** guardar sessão, e um `state` forjado não passa. Sem isso, o código
  de autorização de uma loja poderia ser trocado pela conta de outra.
- **O pedido de autorização é gravado.** Ficam só os hashes, e o primeiro retorno o consome; pedido
  novo da mesma loja substitui o anterior, e trocar ou revogar a chave que o pediu o encerra.
- **A renovação acontece no serviço, não no cliente.** O cliente HTTP não guarda
  token; quem persiste é este módulo, e ele renova antes de entregar o cliente. Um
  token vencido nunca chega numa operação de compra.
- **Sandbox é registrado na credencial.** Autorizar no sandbox e comprar em produção
  é erro caro; misturar os dois é recusado em vez de "funcionar torto".
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import secrets
import time
import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.crypto import Cofre, aad_do_tenant
from app.db.empresa_travada import travar_empresa
from app.db.models.frete import FreteAutorizacao, FreteCredencial
from app.db.models.tenant import Tenant
from app.frete.client import MelhorEnvioClient
from app.frete.oauth import (
    ErroDeAutorizacao,
    ErroMelhorEnvio,
    TokenOAuth,
    renovar,
    trocar_codigo,
)
from app.tenants.chaves import principal_em_vigor

logger = logging.getLogger(__name__)

#: Janela do `state`. Autorização é ato de minutos, não de horas.
VALIDADE_ESTADO = 15 * 60


class ErroDeFrete(Exception):
    """Falha de configuração ou de credencial do frete."""


class NaoAutorizado(ErroDeFrete):
    """O lojista ainda não autorizou o aplicativo (ou revogou)."""


class EstadoInvalido(ErroDeFrete):
    """`state` do callback inválido, expirado ou de outro tenant."""


def _chave(settings: Settings) -> bytes:
    return settings.master_key()


def _cofre(settings: Settings) -> Cofre:
    return Cofre(_chave(settings))


def _assinar(payload: str, settings: Settings) -> str:
    assinatura = hmac.new(_chave(settings), payload.encode(), hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(assinatura).decode().rstrip("=")


def gerar_estado(tenant_id: uuid.UUID, settings: Settings | None = None) -> str:
    """`state` assinado: `<tenant>.<timestamp>.<sorteio>.<assinatura>`. O sorteio separa dois pedidos do mesmo segundo."""
    conf = settings or get_settings()
    payload = f"{tenant_id}.{int(time.time())}.{secrets.token_urlsafe(16)}"
    return f"{payload}.{_assinar(payload, conf)}"


def ler_estado(state: str, settings: Settings | None = None) -> uuid.UUID:
    """Valida o `state` e devolve o tenant. Levanta se algo não confere."""
    conf = settings or get_settings()
    partes = (state or "").split(".")
    if len(partes) != 4:
        raise EstadoInvalido("state malformado")
    tenant_bruto, carimbo, sorteio, assinatura = partes

    esperado = _assinar(f"{tenant_bruto}.{carimbo}.{sorteio}", conf)
    if not hmac.compare_digest(assinatura, esperado):
        raise EstadoInvalido("state com assinatura inválida")

    try:
        momento = int(carimbo)
    except ValueError as exc:
        raise EstadoInvalido("state com carimbo inválido") from exc

    if abs(time.time() - momento) > VALIDADE_ESTADO:
        raise EstadoInvalido("state expirado: refaça a autorização (a janela é de 15 minutos)")

    try:
        return uuid.UUID(tenant_bruto)
    except ValueError as exc:
        raise EstadoInvalido("state sem tenant válido") from exc


def _hash_do_estado(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


async def abrir_pedido(
    sessao: AsyncSession, tenant: Tenant, settings: Settings | None = None
) -> str:
    """`state` novo para a loja, gravado como o pedido em aberto no lugar do anterior. Quem chama faz o commit."""
    state = gerar_estado(tenant.id, settings)
    pedido = {"estado_hash": _hash_do_estado(state), "chave_hash": tenant.api_key_hash}
    await sessao.execute(
        insert(FreteAutorizacao)
        .values(tenant_id=tenant.id, **pedido)
        .on_conflict_do_update(index_elements=[FreteAutorizacao.tenant_id], set_=pedido)
    )
    return state


async def consumir_pedido(sessao: AsyncSession, tenant_id: uuid.UUID, state: str) -> str:
    """Encerra o pedido em aberto deste `state` (já conferido por `ler_estado`) e devolve o hash da chave que o fez.

    O `DELETE` encerra o pedido. Quem chama faz o commit antes da rede.
    """
    chave_hash = await sessao.scalar(
        delete(FreteAutorizacao)
        .where(
            FreteAutorizacao.tenant_id == tenant_id,
            FreteAutorizacao.estado_hash == _hash_do_estado(state),
        )
        .returning(FreteAutorizacao.chave_hash)
    )
    if chave_hash is None:
        raise EstadoInvalido("state já usado ou trocado por outro pedido: refaça a autorização")
    return chave_hash


async def exigir_pedido_ainda_valido(
    sessao: AsyncSession, tenant_id: uuid.UUID, chave_hash: str
) -> None:
    """Trava a empresa e recusa o pedido se a chave que o fez não vale mais, por troca, prazo ou corte da plataforma.

    `chave_hash` é o que `consumir_pedido` devolveu. O corte troca o hash da principal, e só ela alcança a rota que pede.
    """
    tenant = await travar_empresa(sessao, tenant_id)
    if tenant.api_key_hash != chave_hash or not principal_em_vigor(tenant):
        raise EstadoInvalido(
            "o acesso que pediu esta autorização foi revogado: refaça a autorização"
        )


async def salvar(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    token: TokenOAuth,
    *,
    sandbox: bool,
    settings: Settings | None = None,
) -> FreteCredencial:
    """Guarda (ou substitui) a credencial do tenant, com os tokens selados."""
    conf = settings or get_settings()
    cofre = _cofre(conf)
    aad = aad_do_tenant(tenant_id)

    existente = await por_tenant(sessao, tenant_id)
    credencial = existente or FreteCredencial(tenant_id=tenant_id)

    credencial.access_token_selado = cofre.selar(token.access_token.encode(), aad=aad)
    if token.refresh_token:
        credencial.refresh_token_selado = cofre.selar(token.refresh_token.encode(), aad=aad)
    credencial.expira_em = token.expira_em
    credencial.escopo = token.escopo
    credencial.sandbox = sandbox
    credencial.ativo = True
    credencial.renovado_em = datetime.now(UTC)

    if existente is None:
        sessao.add(credencial)
    await sessao.flush()
    return credencial


async def por_tenant(sessao: AsyncSession, tenant_id: uuid.UUID) -> FreteCredencial | None:
    resultado = await sessao.execute(
        select(FreteCredencial).where(FreteCredencial.tenant_id == tenant_id)
    )
    return resultado.scalars().first()


async def revogar(sessao: AsyncSession, tenant_id: uuid.UUID) -> bool:
    """Marca como inativa e apaga os tokens selados."""
    credencial = await por_tenant(sessao, tenant_id)
    if credencial is None:
        return False
    credencial.ativo = False
    credencial.access_token_selado = b""
    credencial.refresh_token_selado = None
    credencial.expira_em = None
    await sessao.flush()
    return True


def trocar_codigo_por_token(
    code: str, sandbox: bool, settings: Settings | None = None
) -> TokenOAuth:
    """Troca o `code` do callback por tokens, usando as credenciais do app."""
    conf = settings or get_settings()
    if not conf.melhor_envio_client_id or not conf.melhor_envio_client_secret:
        raise ErroDeFrete(
            "MELHOR_ENVIO_CLIENT_ID e MELHOR_ENVIO_CLIENT_SECRET não configurados: "
            "sem eles não há como trocar o código por token"
        )
    return trocar_codigo(
        code=code,
        client_id=conf.melhor_envio_client_id,
        client_secret=conf.melhor_envio_client_secret,
        redirect_uri=conf.melhor_envio_redirect_uri,
        sandbox=sandbox,
    )


async def _token_valido(
    sessao: AsyncSession, credencial: FreteCredencial, settings: Settings
) -> TokenOAuth:
    """Devolve um token utilizável, renovando se estiver perto de vencer."""
    if not credencial.ativo:
        raise NaoAutorizado(
            "o Melhor Envio não está autorizado para este tenant; use GET /v1/fretes/oauth/iniciar"
        )

    cofre = _cofre(settings)
    aad = aad_do_tenant(credencial.tenant_id)
    access = cofre.abrir(credencial.access_token_selado, aad=aad).decode()

    token = TokenOAuth(
        access_token=access,
        refresh_token=None,
        expira_em=credencial.expira_em,
    )
    if not token.expirado:
        return token

    atual = credencial
    if getattr(credencial, "id", None) is not None:
        # Serializa a renovação na linha da credencial. Sem isto, duas requisições com o token
        # vencido chamam o provedor ao mesmo tempo com o MESMO `refresh_token`; ele rotaciona o
        # valor, e a última gravação vence — a outra fica com um refresh que o provedor invalidou.
        travada = await sessao.execute(
            select(FreteCredencial)
            .where(FreteCredencial.id == credencial.id)
            .with_for_update()
            # `populate_existing`: a linha pode já estar no identity map com o token velho; sem
            # isto o `SELECT ... FOR UPDATE` devolveria o objeto cacheado e a rechecagem mentiria.
            .execution_options(populate_existing=True)
        )
        atual = travada.scalars().first() or credencial
        token = TokenOAuth(
            access_token=cofre.abrir(atual.access_token_selado, aad=aad).decode(),
            refresh_token=None,
            expira_em=atual.expira_em,
        )
        if not token.expirado:
            # Outra requisição renovou enquanto esperávamos a trava: usa o token dela.
            return token

    if not atual.refresh_token_selado:
        raise NaoAutorizado(
            "o acesso ao Melhor Envio venceu e não há refresh_token: "
            "refaça a autorização em GET /v1/fretes/oauth/iniciar"
        )

    refresh = cofre.abrir(atual.refresh_token_selado, aad=aad).decode()
    try:
        # `renovar` usa httpx síncrono: chamado direto daqui, ele para o event loop do worker
        # inteiro durante o round-trip. Em thread separada o loop segue atendendo as outras
        # requisições, e aí a trava de linha acima passa a ser o que impede a renovação dupla.
        novo = await asyncio.to_thread(
            renovar,
            refresh_token=refresh,
            client_id=settings.melhor_envio_client_id,
            client_secret=settings.melhor_envio_client_secret,
            sandbox=credencial.sandbox,
        )
    except ErroDeAutorizacao as exc:
        # Autorização recusada (ex.: `Client invalid`): o refresh não serve mais, e insistir não
        # resolve — desativar é honesto, porque só o lojista reautoriza.
        credencial.ativo = False
        await sessao.flush()
        raise NaoAutorizado(
            "não foi possível renovar o acesso ao Melhor Envio "
            f"({type(exc).__name__}); o lojista precisa autorizar de novo"
        ) from exc
    except ErroMelhorEnvio as exc:
        # Rede, 5xx ou resposta inválida: é transitório. Desativar aqui obrigaria o lojista a
        # reautorizar por causa de um timeout, e a credencial ficaria barrada mesmo depois de a
        # rede voltar (o `ativo` é checado antes de renovar).
        raise ErroDeFrete(
            "não foi possível renovar o acesso ao Melhor Envio agora "
            f"({type(exc).__name__}); tente a cotação novamente"
        ) from exc

    await salvar(sessao, credencial.tenant_id, novo, sandbox=credencial.sandbox, settings=settings)
    logger.info("melhor_envio_token_renovado", extra={"tenant": str(credencial.tenant_id)})
    return novo


async def cliente_para(
    sessao: AsyncSession, tenant_id: uuid.UUID, settings: Settings | None = None
) -> MelhorEnvioClient:
    """Cliente pronto para uso, com token válido (renovando se preciso)."""
    conf = settings or get_settings()
    credencial = await por_tenant(sessao, tenant_id)
    if credencial is None:
        raise NaoAutorizado(
            "este tenant ainda não autorizou o Melhor Envio; use GET /v1/fretes/oauth/iniciar"
        )
    token = await _token_valido(sessao, credencial, conf)
    return MelhorEnvioClient(token.access_token, sandbox=credencial.sandbox)
