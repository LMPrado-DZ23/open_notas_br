"""Regras de negócio de tenant.

Duas invariantes que este módulo protege:

1. Slug é único por consumidor: é o nome que o dono dá à empresa.
2. A API key em claro só existe no instante da criação/rotação. Depois disso, o
   servidor só conhece o hash. Não há "recuperar chave".
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Self

from sqlalchemy.exc import IntegrityError, NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession

from app.consumidores.escopos import ESCOPOS_DA_EMPRESA
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.security import (
    gerar_api_key,
    gerar_segredo_webhook,
    hash_api_key,
)
from app.core.vault import selar
from app.db.empresa_travada import Reconferir, travar_empresa
from app.db.models.consumidor import CONSUMIDOR_PADRAO_ID
from app.db.models.enums import StatusTenant
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.tenants import chaves, revogacao
from app.tenants import repository as repo
from app.tenants.schemas import TenantCreate
from app.webhooks import segredo


class ErroDeTenant(Exception):
    """Base dos erros de domínio de tenant."""


class SlugJaExiste(ErroDeTenant):
    """O consumidor já tem empresa com o slug informado."""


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
    escopos: list[str] | None = None,
    expira_em: datetime | None = None,
    origem: str | None = None,
) -> tuple[Tenant, str, str | None]:
    """Cria tenant, API key e segredo de webhook.

    Devolve ``(tenant, api_key_em_claro, webhook_secret_em_claro)``. Os dois
    segredos não são recuperáveis depois desta chamada.

    `consumidor_id` é o consumidor **dono** (ADR 0015). Gravado sempre de forma explícita: o `DEFAULT` da coluna
    existe só para código antigo durante o deploy, e a fase contract da migration o remove. `escopos` e `expira_em` são os
    da chave; `escopos` nulo é chave sem restrição. `origem`: o que a emite (`app.consumidores.origem`).
    """
    if await repo.por_slug(sessao, consumidor_id, dados.slug) is not None:
        raise SlugJaExiste(f"já existe tenant com o slug {dados.slug!r}")

    chave_completa, prefixo, chave_hash = gerar_api_key()

    tenant = Tenant(
        slug=dados.slug,
        consumidor_id=consumidor_id,
        nome=dados.nome,
        email_contato=str(dados.email_contato) if dados.email_contato else None,
        status=StatusTenant.ATIVO,
        api_key_prefix=prefixo,
        api_key_hash=chave_hash,
        api_key_escopos=escopos,
        api_key_expira_em=expira_em,
        api_key_origem=origem,
        webhook_url=dados.webhook_url,
        webhook_origem=origem if dados.webhook_url else None,
    )

    try:
        sessao.add(tenant)
        await sessao.flush()
    except IntegrityError as exc:
        await sessao.rollback()
        raise SlugJaExiste(f"já existe tenant com o slug {dados.slug!r}") from exc

    # Depois do flush: o aad amarra o segredo ao id do tenant, que só existe após o INSERT.
    segredo_webhook = novo_segredo_de_webhook(tenant)
    await sessao.flush()
    return tenant, chave_completa, segredo_webhook


def novo_segredo_de_webhook(tenant: Tenant) -> str | None:
    """Segredo do webhook informado na criação, selado no tenant; em claro, só no retorno. Sem webhook, nenhum."""
    if not tenant.webhook_url:
        return None
    valor = gerar_segredo_webhook()
    tenant.webhook_secret_selado = selar(valor.encode("utf-8"), aad=segredo.aad(tenant))
    return valor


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
    origem: str | None = None,
) -> tuple[Tenant, str]:
    """Gera nova API key e invalida a anterior. Sem limite: quem pede com a própria chave usa `rotacionar_pela_chave`,
    a plataforma usa `emitir_chave` e o consumidor dono, `trocar_pelo_dono`.

    `dias_validade` define prazo (None = sem prazo). A rotação **limpa a revogação**: chave nova é
    credencial nova, e manter o carimbo de revogação faria a chave recém-emitida nascer morta.
    """
    tenant = await repo.por_id(sessao, tenant_id)
    if tenant is None:
        raise ErroDeTenant(f"tenant {tenant_id} não encontrado")

    await chaves.encerrar_anteriores(sessao, tenant_id)
    return await _gravar_chave_nova(
        sessao,
        tenant,
        expira_em=datetime.now(UTC) + timedelta(days=dias_validade) if dias_validade else None,
        escopos=escopos,
        origem=origem,
    )


async def _gravar_chave_nova(
    sessao: AsyncSession,
    tenant: Tenant,
    *,
    expira_em: datetime | None,
    escopos: list[str] | None,
    origem: str | None = None,
) -> tuple[Tenant, str]:
    """Com a empresa travada. A revogação que ainda não entrou na trilha entra antes da chave que a sucede. Sem `origem`, fica a da
    atual: é a própria chave que se troca, ou a criação que se repete."""
    await revogacao.registrar_anotadas(sessao, tenant)
    chave_completa, prefixo, chave_hash = gerar_api_key()
    tenant.api_key_prefix = prefixo
    tenant.api_key_hash = chave_hash
    tenant.api_key_origem = origem or tenant.api_key_origem
    tenant.api_key_rotacionada_em = datetime.now(UTC)
    tenant.api_key_revogada_em = None
    tenant.api_key_expira_em = expira_em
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
    """Rotação pedida com a própria chave (`tenant` travado e reconferido, `deps.tenant_reconferido`): a nova nunca pode mais que a atual.

    O que não for pedido é herdado, prazo e escopos. Escopo que a atual não tem, ou prazo além do dela, é recusado com
    `ESCOPO_INSUFICIENTE`. Chave sem escopos declarados pode pedir qualquer um, menos `producao`.
    """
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
    credencial. `escopos_atuais` nulo é a chave sem escopos declarados: só lhe falta `producao`, que ela também não usa e só
    a plataforma concede.
    """
    a_mais = sorted(
        {"producao"} & set(escopos)
        if escopos_atuais is None
        else set(escopos) - set(escopos_atuais)
    )
    if a_mais:
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe=(
                "só dá para conceder escopos que a credencial em uso já tem; ampliar é operação de plataforma. "
                "Escopos a mais: " + ", ".join(a_mais)
            ),
            escopos_a_mais=a_mais,
            escopos=None if escopos_atuais is None else sorted(escopos_atuais),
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


async def travar(sessao: AsyncSession, tenant_id: uuid.UUID) -> Tenant:
    """`travar_empresa` para quem recebe o id do pedido: inexistente é `ErroDeTenant`."""
    try:
        return await travar_empresa(sessao, tenant_id)
    except NoResultFound as exc:
        raise ErroDeTenant(f"tenant {tenant_id} não encontrado") from exc


async def emitir_chave(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    ator: str,
    dias_validade: int | None,
    escopos: list[str] | None,
    origem: str | None = None,
    reconferir: Reconferir | None = None,
    confirmar_perda_de_producao: bool = True,
) -> TrocaFeita:
    """Chave nova para um tenant que já existe, por quem está **acima** da chave: pode ampliar escopo e prazo.

    Não limita nem confere quem pede: isso é da rota. A anterior deixa de valer no commit, inclusive se estava vencida ou
    revogada. A trilha leva `ator`, os dois prefixos, os escopos e o prazo. Tenant inexistente: `ErroDeTenant`.

    `reconferir` é de quem pede com chave de serviço: o pedido que esperava enquanto a plataforma cortava o acesso cai com ele.
    Sem `confirmar_perda_de_producao`, a troca que tiraria `producao` em vigor é `PRODUCAO_SERIA_PERDIDA`.
    """
    # A trava põe em fila a rotação do próprio tenant, que relê a linha e recusa: a chave que vale é a daqui.
    if reconferir is None:
        atual = await travar(sessao, tenant_id)
    else:
        atual = await revogacao.travar_para_chave_nova(sessao, tenant_id, reconferir)
    perde = "producao" not in (escopos or ()) and await chaves.producao_em_vigor(sessao, atual)
    if perde and not confirmar_perda_de_producao:
        raise ErroDeCliente(CodigoErro.PRODUCAO_SERIA_PERDIDA)
    antes = ChaveAntes.de(atual)
    tenant, chave = await rotacionar_chave(
        sessao, tenant_id, dias_validade=dias_validade, escopos=escopos, origem=origem
    )
    await registrar_troca_de_chave(
        sessao,
        tenant,
        acao="tenant.emitir_chave",
        resultado="emitida",
        ator=ator,
        antes=antes,
    )
    return TrocaFeita(tenant, chave, None, producao_retirada=perde)


async def repor_chave_da_criacao(
    sessao: AsyncSession, tenant: Tenant, *, ator: str
) -> tuple[str, str | None]:
    """Chave nova no lugar da que a criação entregou e nunca foi usada, com os mesmos escopos e prazo; o segredo do webhook, que
    só saiu naquela resposta, também é refeito. Se é o caso de repor, quem decide é `consumidores.criacao`."""
    antes = ChaveAntes.de(tenant)
    _, chave = await _gravar_chave_nova(
        sessao, tenant, expira_em=antes.expira_em, escopos=antes.escopos
    )
    segredo_webhook = novo_segredo_de_webhook(tenant)
    await registrar_troca_de_chave(
        sessao,
        tenant,
        acao="tenant.repor_chave_da_criacao",
        resultado="reposta",
        ator=ator,
        antes=antes,
    )
    return chave, segredo_webhook


#: Teto da sobreposição na troca: o bastante para a API e o worker de quem chama passarem à chave nova.
SOBREPOSICAO_MAXIMA_S = 900


@dataclass(frozen=True, slots=True)
class TrocaPeloDono:
    """O que o consumidor dono pediu. `escopos` nulo herda; `herdar_prazo` diz que o prazo não foi pedido."""

    escopos: list[str] | None
    dias_validade: int | None
    herdar_prazo: bool
    sobreposicao_segundos: int


@dataclass(frozen=True, slots=True)
class TrocaFeita:
    """`anterior_ate` nulo: a anterior já não vale. `producao_retirada`: a anterior tinha `producao` e a nova não; na emissão pela
    administração, só se ela ainda valia."""

    tenant: Tenant
    chave: str
    anterior_ate: datetime | None
    producao_retirada: bool


async def trocar_pelo_dono(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    pedido: TrocaPeloDono,
    *,
    ator: str,
    expira_da_credencial: datetime | None,
    reconferir: Reconferir | None = None,
    origem: str | None = None,
) -> TrocaFeita:
    """Chave principal nova pedida pelo consumidor dono, sem a atual. A rota já conferiu que ele é o dono.

    Mesma conta: só a credencial muda. Pode ampliar o que a atual tem, menos `producao`, que só a plataforma dá. A troca
    nunca a cria, devolve nem prolonga: passa adiante só a que está em vigor, até o vencimento dela. Vencida ou revogada a
    chave, a nova sai sem ela. Chave sem escopos declarados vira lista explícita. O prazo também nunca passa do da
    credencial que pede.
    """
    # A mesma trava da rotação pela própria chave e da revogação: a que chegar depois relê a linha.
    tenant = await revogacao.travar_para_chave_nova(sessao, tenant_id, reconferir)
    antes = ChaveAntes.de(tenant)
    if "producao" in (pedido.escopos or ()) and "producao" not in (antes.escopos or ()):
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe="o escopo `producao` só é dado pela administração da plataforma; a troca mantém o que já existe",
            escopos_a_mais=["producao"],
        )
    escopos = antes.escopos if pedido.escopos is None else pedido.escopos
    if escopos is None:
        escopos = list(ESCOPOS_DA_EMPRESA)
    if "producao" in escopos and not chaves.principal_em_vigor(tenant):
        escopos = [escopo for escopo in escopos if escopo != "producao"]
    expira_em = _prazo_da_troca(
        pedido, antes.expira_em, expira_da_credencial, prolonga="producao" not in escopos
    )
    ate: datetime | None = None
    if pedido.sobreposicao_segundos:
        # As anteriores ainda na janela ficam: se a resposta da troca se perdeu, repetir não derruba quem ainda usa a antiga.
        ate = await chaves.manter_anterior(
            sessao, tenant, ate=datetime.now(UTC) + timedelta(seconds=pedido.sobreposicao_segundos)
        )
    else:
        await chaves.encerrar_anteriores(sessao, tenant_id)
    _, chave = await _gravar_chave_nova(
        sessao,
        tenant,
        expira_em=expira_em,
        escopos=escopos,
        origem=origem,
    )
    await registrar_troca_de_chave(
        sessao,
        tenant,
        acao="tenant.trocar_chave_pelo_dono",
        resultado="trocada",
        ator=ator,
        antes=antes,
        sobreposicao_ate=ate,
    )
    podia = antes.escopos is None or "producao" in antes.escopos
    return TrocaFeita(tenant, chave, ate, producao_retirada=podia and "producao" not in escopos)


def _prazo_da_troca(
    pedido: TrocaPeloDono,
    atual: datetime | None,
    da_credencial: datetime | None,
    *,
    prolonga: bool,
) -> datetime | None:
    """O vencimento da chave nova. Sem `prolonga`, o pedido também não passa do da atual."""
    agora = datetime.now(UTC)
    if pedido.herdar_prazo and atual is not None:
        if atual <= agora:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe="a chave atual já venceu: informe `dias_validade` (`null` para sem prazo)",
            )
        return min(atual, da_credencial) if da_credencial else atual
    limites = [p for p in (da_credencial, None if prolonga else atual) if p is not None]
    return limitar_a_credencial(
        None,
        min(limites, default=None),
        escopos=(),
        expira_em=agora + timedelta(days=pedido.dias_validade) if pedido.dias_validade else None,
    )


@dataclass(frozen=True, slots=True)
class ChaveAntes:
    """A chave principal como estava antes da troca, para a trilha."""

    prefixo: str
    escopos: list[str] | None
    expira_em: datetime | None

    @classmethod
    def de(cls, tenant: Tenant) -> Self:
        return cls(tenant.api_key_prefix, tenant.api_key_escopos, tenant.api_key_expira_em)


def _escopos_na_trilha(escopos: list[str] | None) -> str:
    return "sem restrição" if escopos is None else ", ".join(escopos)


def _prazo_na_trilha(expira_em: datetime | None) -> str:
    return "sem prazo" if expira_em is None else expira_em.isoformat()


async def registrar_troca_de_chave(
    sessao: AsyncSession,
    tenant: Tenant,
    *,
    acao: str,
    resultado: str,
    ator: str,
    antes: ChaveAntes,
    sobreposicao_ate: datetime | None = None,
) -> None:
    """A troca na trilha: prefixos, escopos e prazo, antes e depois. Nunca a chave nem o hash."""
    await auditoria.registrar(
        sessao,
        acao=acao,
        recurso_tipo="tenant",
        recurso_id=str(tenant.id),
        tenant_id=tenant.id,
        ator=ator,
        resultado=resultado,
        detalhe={
            "prefixo_anterior": antes.prefixo,
            "prefixo_novo": tenant.api_key_prefix,
            "escopos_anteriores": _escopos_na_trilha(antes.escopos),
            "escopos": _escopos_na_trilha(tenant.api_key_escopos),
            "expira_em_anterior": _prazo_na_trilha(antes.expira_em),
            "expira_em": _prazo_na_trilha(tenant.api_key_expira_em),
            "sobreposicao_ate": sobreposicao_ate.isoformat() if sobreposicao_ate else None,
        },
    )


async def revogar_chaves(
    sessao: AsyncSession, tenant_id: uuid.UUID, *, ator: str
) -> tuple[Tenant, int]:
    """Corta toda chave da empresa sem emitir outra: a principal, as anteriores em sobreposição e as adicionais.

    O hash vira valor aleatório: a chave antiga deixa de casar em **qualquer** busca. A empresa fica sem chave até que a
    plataforma ou o consumidor dono emita outra. Devolve quantas caíram além da principal. O vínculo é credencial de outro
    consumidor: quem o encerra é `consumidores.service.revogar_acesso`. Não passa pela trilha: só anota o que registrar depois
    (`revogacao`). Repetir não muda a principal já revogada.
    """
    # Com trava: a troca ou a criação em curso termina antes, e a chave que ela deixou é encerrada aqui.
    tenant = await travar(sessao, tenant_id)

    tenant.acesso_revogado_em = datetime.now(UTC)
    encerradas = await chaves.encerrar_todas(sessao, tenant, ator=ator)
    if tenant.api_key_revogada_em is None:
        tenant.api_key_hash = secrets.token_hex(32)
        tenant.api_key_revogada_em = datetime.now(UTC)
        tenant.api_key_expira_em = None
        revogacao.anotar(
            tenant,
            acao="tenant.revogar_chave",
            recurso_tipo="tenant",
            recurso_id=tenant.id,
            ator=ator,
            resultado="revogada",
            detalhe={"prefixo_anterior": tenant.api_key_prefix},
        )
        await sessao.flush()
    return tenant, encerradas


async def definir_config_fiscal(
    sessao: AsyncSession, tenant_id: uuid.UUID, dados: dict[str, object]
) -> TenantFiscalConfig:
    """Cria ou atualiza a configuração fiscal do município/ambiente."""
    return await repo.upsert_config(sessao, tenant_id, dados)
