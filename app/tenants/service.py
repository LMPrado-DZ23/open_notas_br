"""Regras de negócio de tenant.

Duas invariantes que este módulo protege:

1. Slug é único globalmente — é o identificador que o parceiro usa na URL.
2. A API key em claro só existe no instante da criação/rotação. Depois disso, o
   servidor só conhece o hash. Não há "recuperar chave".
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Collection
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.security import (
    gerar_api_key,
    gerar_segredo_webhook,
    hash_api_key,
)
from app.core.vault import selar
from app.db.models.consumidor import CONSUMIDOR_PADRAO_ID
from app.db.models.enums import StatusTenant
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.tenants import repository as repo
from app.tenants.schemas import TenantCreate
from app.webhooks import segredo


class ErroDeTenant(Exception):
    """Base dos erros de domínio de tenant."""


class SlugJaExiste(ErroDeTenant):
    """Já existe tenant com o slug informado."""


class TenantSuspenso(ErroDeTenant):
    """O tenant existe, mas está suspenso."""


class CredencialInvalida(ErroDeTenant):
    """API key desconhecida."""


class CredencialExpirada(ErroDeTenant):
    """API key válida, mas fora do prazo. Distinta de inválida: o dono precisa saber que expirou."""


class CredencialRevogada(ErroDeTenant):
    """API key revogada (vazamento, desligamento). Não volta a valer por rotação."""


async def criar_tenant(
    sessao: AsyncSession,
    dados: TenantCreate,
    *,
    consumidor_id: uuid.UUID = CONSUMIDOR_PADRAO_ID,
) -> tuple[Tenant, str, str | None]:
    """Cria tenant, API key e segredo de webhook.

    Devolve ``(tenant, api_key_em_claro, webhook_secret_em_claro)``. Os dois
    segredos não são recuperáveis depois desta chamada.

    `consumidor_id` é o consumidor **dono** (ADR 0015). Gravado sempre de forma explícita: o `DEFAULT` da coluna
    existe só para código antigo durante o deploy, e a fase contract da migration o remove.
    """
    if await repo.por_slug(sessao, dados.slug) is not None:
        raise SlugJaExiste(f"já existe tenant com o slug {dados.slug!r}")

    chave_completa, prefixo, chave_hash = gerar_api_key()

    segredo_webhook: str | None = None
    if dados.webhook_url:
        # Gerado agora, selado depois do flush: o aad amarra o segredo ao id do
        # tenant, e o id só existe após o INSERT.
        segredo_webhook = gerar_segredo_webhook()

    tenant = Tenant(
        slug=dados.slug,
        consumidor_id=consumidor_id,
        nome=dados.nome,
        email_contato=str(dados.email_contato) if dados.email_contato else None,
        status=StatusTenant.ATIVO,
        api_key_prefix=prefixo,
        api_key_hash=chave_hash,
        webhook_url=dados.webhook_url,
    )

    try:
        sessao.add(tenant)
        await sessao.flush()
    except IntegrityError as exc:
        await sessao.rollback()
        raise SlugJaExiste(f"já existe tenant com o slug {dados.slug!r}") from exc

    if dados.webhook_url and segredo_webhook is not None:
        tenant.webhook_secret_selado = selar(
            segredo_webhook.encode("utf-8"), aad=segredo.aad(tenant)
        )
        await sessao.flush()

    return tenant, chave_completa, segredo_webhook


async def autenticar(sessao: AsyncSession, api_key: str) -> Tenant:
    """Resolve o tenant dono da API key.

    Levanta `CredencialInvalida` para chave desconhecida e `TenantSuspenso` para
    conta suspensa. A mensagem não distingue "não existe" de "tem formato errado"
    para não dar pista a quem sonda.
    """
    if not api_key or len(api_key) < 16:
        raise CredencialInvalida("API key ausente ou com formato inválido")

    hash_recebido = hash_api_key(api_key)
    tenant = await repo.por_hash_de_chave(sessao, hash_recebido)
    if tenant is None:
        raise CredencialInvalida("API key inválida")

    if tenant.status is not StatusTenant.ATIVO:
        raise TenantSuspenso("conta suspensa")

    agora = datetime.now(UTC)
    if tenant.api_key_revogada_em is not None:
        raise CredencialRevogada("API key revogada")
    expira = tenant.api_key_expira_em
    if expira is not None:
        # Comparação com fuso: o banco devolve aware, mas o teste pode gravar naive.
        if expira.tzinfo is None:
            expira = expira.replace(tzinfo=UTC)
        if agora >= expira:
            raise CredencialExpirada("API key expirada")

    return tenant


async def rotacionar_chave(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    dias_validade: int | None = None,
    escopos: list[str] | None = None,
) -> tuple[Tenant, str]:
    """Gera nova API key e invalida a anterior. Sem limite: quem pede com a própria chave usa `rotacionar_pela_chave`,
    quem está acima dela (plataforma ou dono) usa `emitir_chave`.

    `dias_validade` define prazo (None = sem prazo). A rotação **limpa a revogação**: chave nova é
    credencial nova, e manter o carimbo de revogação faria a chave recém-emitida nascer morta.
    """
    tenant = await repo.por_id(sessao, tenant_id)
    if tenant is None:
        raise ErroDeTenant(f"tenant {tenant_id} não encontrado")

    chave_completa, prefixo, chave_hash = gerar_api_key()
    agora = datetime.now(UTC)
    tenant.api_key_prefix = prefixo
    tenant.api_key_hash = chave_hash
    tenant.api_key_rotacionada_em = agora
    tenant.api_key_revogada_em = None
    tenant.api_key_expira_em = agora + timedelta(days=dias_validade) if dias_validade else None
    # `None` = sem restrição (chaves legadas/amplas). Lista vazia = **nenhum escopo**, e agora é
    # gravada como veio: antes `escopos or None` transformava `[]` em "sem restrição", ou seja, pedir
    # nenhum escopo concedia todos — fail-open. Quem quer chave ampla omite o campo.
    tenant.api_key_escopos = list(escopos) if escopos is not None else None
    await sessao.flush()
    return tenant, chave_completa


async def rotacionar_pela_chave(
    sessao: AsyncSession,
    tenant: Tenant,
    *,
    dias_validade: int | None = None,
    escopos: list[str] | None = None,
) -> tuple[Tenant, str]:
    """Rotação pedida com a própria chave (`tenant` como a autenticação o leu): a nova nunca pode mais que a atual.

    O que não for pedido é herdado, prazo e escopos. Escopo que a atual não tem, ou prazo além do dela, é recusado com
    `ESCOPO_INSUFICIENTE`. Chave sem restrição pode tudo.

    A linha é travada e relida: se a chave que autenticou foi trocada ou revogada enquanto isso, `CredencialInvalida`,
    para a rotação não desfazer a revogação.
    """
    autenticada = tenant.api_key_hash
    await sessao.refresh(tenant, with_for_update=True)
    if tenant.api_key_hash != autenticada:
        raise CredencialInvalida("a chave foi trocada ou revogada durante a rotação")

    atuais = tenant.api_key_escopos
    expira_em = limitar_a_credencial(
        atuais,
        tenant.api_key_expira_em,
        escopos=escopos or (),
        expira_em=datetime.now(UTC) + timedelta(days=dias_validade) if dias_validade else None,
    )
    _, chave = await rotacionar_chave(
        sessao,
        tenant.id,
        dias_validade=dias_validade,
        escopos=atuais if escopos is None else escopos,
    )
    tenant.api_key_expira_em = expira_em
    return tenant, chave


def limitar_a_credencial(
    escopos_atuais: Collection[str] | None,
    expira_atual: datetime | None,
    *,
    escopos: Collection[str],
    expira_em: datetime | None,
) -> datetime | None:
    """O que uma credencial cria com ela mesma (chave, vínculo, outra credencial) nunca pode mais que ela.

    Escopo a mais ou prazo maior é `ESCOPO_INSUFICIENTE`. Devolve o prazo a gravar: o pedido ou, sem pedido, o da
    credencial. `escopos_atuais` nulo é a chave sem restrição.
    """
    if escopos_atuais is not None and (a_mais := sorted(set(escopos) - set(escopos_atuais))):
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe=(
                "só dá para conceder escopos que a credencial em uso já tem; ampliar é operação de plataforma. "
                "Escopos a mais: " + ", ".join(a_mais)
            ),
            escopos_a_mais=a_mais,
            escopos=sorted(escopos_atuais),
        )
    if expira_em is None or expira_atual is None:
        return expira_em or expira_atual
    if expira_em > expira_atual:
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe=(
                "não dá para conceder mais tempo que o da credencial em uso; sem prazo no pedido, vale o dela"
            ),
            expira_em=expira_atual.isoformat(),
        )
    return expira_em


async def emitir_chave(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    ator: str,
    dias_validade: int | None,
    escopos: list[str] | None,
) -> tuple[Tenant, str]:
    """Chave nova para um tenant que já existe, por quem está **acima** da chave: pode ampliar escopo e prazo.

    Não limita nem confere quem pede: isso é da rota. A anterior deixa de valer no commit, inclusive se estava vencida ou
    revogada. A trilha leva `ator`, os dois prefixos, os escopos e o prazo. Tenant inexistente: `ErroDeTenant`.
    """
    # A trava põe em fila a rotação do próprio tenant, que relê a linha e recusa: a chave que vale é a daqui.
    atual = await sessao.get(Tenant, tenant_id, with_for_update=True, populate_existing=True)
    if atual is None:
        raise ErroDeTenant(f"tenant {tenant_id} não encontrado")
    anterior = atual.api_key_prefix
    tenant, chave = await rotacionar_chave(
        sessao, tenant_id, dias_validade=dias_validade, escopos=escopos
    )
    await registrar_troca_de_chave(
        sessao,
        tenant,
        acao="tenant.emitir_chave",
        resultado="emitida",
        ator=ator,
        anterior=anterior,
    )
    return tenant, chave


async def registrar_troca_de_chave(
    sessao: AsyncSession, tenant: Tenant, *, acao: str, resultado: str, ator: str, anterior: str
) -> None:
    """A troca na trilha: prefixos, escopos e prazo. Nunca a chave nem o hash."""
    escopos, expira_em = tenant.api_key_escopos, tenant.api_key_expira_em
    await auditoria.registrar(
        sessao,
        acao=acao,
        recurso_tipo="tenant",
        recurso_id=str(tenant.id),
        tenant_id=tenant.id,
        ator=ator,
        resultado=resultado,
        detalhe={
            "prefixo_anterior": anterior,
            "prefixo_novo": tenant.api_key_prefix,
            "escopos": "sem restrição" if escopos is None else ", ".join(escopos),
            "expira_em": "sem prazo" if expira_em is None else expira_em.isoformat(),
        },
    )


async def revogar_chave(sessao: AsyncSession, tenant_id: uuid.UUID) -> Tenant:
    """Mata a chave atual sem emitir outra.

    O hash vira valor aleatório: a chave antiga deixa de casar em **qualquer** busca, inclusive na
    do próprio dono. Consequência deliberada: o tenant fica sem acesso até que o operador (ou o
    suporte, no modo hospedado) emita outra — é o comportamento correto para chave vazada.
    """
    tenant = await repo.por_id(sessao, tenant_id)
    if tenant is None:
        raise ErroDeTenant(f"tenant {tenant_id} não encontrado")

    tenant.api_key_hash = secrets.token_hex(32)
    tenant.api_key_revogada_em = datetime.now(UTC)
    tenant.api_key_expira_em = None
    await sessao.flush()
    return tenant


async def definir_config_fiscal(
    sessao: AsyncSession, tenant_id: uuid.UUID, dados: dict[str, object]
) -> TenantFiscalConfig:
    """Cria ou atualiza a configuração fiscal do município/ambiente."""
    return await repo.upsert_config(sessao, tenant_id, dados)


async def obter_tenant(sessao: AsyncSession, tenant_id: uuid.UUID) -> Tenant:
    tenant = await repo.por_id(sessao, tenant_id)
    if tenant is None:
        raise ErroDeTenant(f"tenant {tenant_id} não encontrado")
    return tenant
