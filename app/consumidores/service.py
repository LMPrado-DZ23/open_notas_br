"""Regras do multiconsumidor: credencial, alcance de tenant, hierarquia, vínculo e uso (ADR 0015).

Regra de isolamento, a mesma do repositório de tenant: **toda** função que lê recurso recebe o `consumidor_id` de
quem pede e filtra por ele no SQL. Não há "buscar tenant por id" sem consumidor. O alcance de um tenant é decidido
em um único lugar (`tenant_acessivel`): dono ou vínculo ativo; fora disso, `RecursoNaoEncontrado` — a mesma
resposta de recurso que não existe, para não revelar que o tenant de outro consumidor existe.
"""

from __future__ import annotations

import enum
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.batches import service as lotes
from app.consumidores import origem as origens
from app.core.security import PREFIXO_CHAVE_CONSUMIDOR, gerar_api_key, hash_api_key
from app.db.empresa_travada import Reconferir, travar_empresa
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.consumidor import (
    Consumidor,
    CredencialConsumidor,
    Empresa,
    Estabelecimento,
    StatusConsumidor,
    UsoConsumidor,
    VinculoConsumidor,
)
from app.db.models.tenant import Tenant
from app.tenants import chaves, revogacao
from app.tenants import service as tenant_service
from app.tenants.schemas import TenantCreate

#: Métodos contados como leitura no relatório de uso; o resto é escrita.
METODOS_DE_LEITURA = frozenset({"GET", "HEAD", "OPTIONS"})


class ErroConsumidor(Exception):
    """Base dos erros de domínio do multiconsumidor."""


class ConsumidorJaExiste(ErroConsumidor):
    """Slug de consumidor já usado."""


class CredencialInvalida(ErroConsumidor):
    """Chave desconhecida, revogada, expirada ou de consumidor suspenso.

    `motivo` vai para o log; a resposta HTTP é a mesma para todos, como na chave de tenant inválida.
    """

    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


class RecursoNaoEncontrado(ErroConsumidor):
    """Recurso inexistente **ou** fora do alcance do consumidor. As duas coisas têm a mesma resposta."""


class SomenteDono(ErroConsumidor):
    """Operação que só o consumidor dono do tenant pode fazer (o vinculado só lê a hierarquia)."""


class Conflito(ErroConsumidor):
    """Estado que impede a operação (vínculo duplicado, vínculo com o próprio dono, CNPJ repetido)."""


class Relacao(enum.StrEnum):
    """Como o consumidor chega ao tenant."""

    DONO = "dono"
    VINCULADO = "vinculado"


@dataclass(frozen=True, slots=True)
class AcessoConsumidor:
    """Credencial de consumidor já conferida."""

    consumidor: Consumidor
    credencial: CredencialConsumidor


# ---------------------------------------------------------------------------
# Consumidor e credenciais
# ---------------------------------------------------------------------------


def _expiracao(dias_validade: int | None) -> datetime | None:
    return datetime.now(UTC) + timedelta(days=dias_validade) if dias_validade else None


async def criar_consumidor(
    sessao: AsyncSession,
    *,
    slug: str,
    nome: str,
    escopos: Sequence[str],
    origem: str | None = None,
    servico_id: uuid.UUID | None = None,
) -> tuple[Consumidor, CredencialConsumidor, str]:
    """Cria o consumidor e a primeira credencial. A chave em claro só existe no retorno. `servico_id`: quem o administra."""
    consumidor = Consumidor(
        slug=slug, nome=nome, status=StatusConsumidor.ATIVO.value, servico_id=servico_id
    )
    try:
        # Savepoint: a violação desfaz só este INSERT, sem expirar o resto da sessão da requisição.
        async with sessao.begin_nested():
            sessao.add(consumidor)
            await sessao.flush()
    except IntegrityError as exc:
        raise ConsumidorJaExiste(f"já existe consumidor com o slug {slug!r}") from exc
    credencial, chave = await emitir_credencial(
        sessao, consumidor.id, nome="inicial", escopos=escopos, dias_validade=None, origem=origem
    )
    return consumidor, credencial, chave


async def listar_consumidores(
    sessao: AsyncSession, *, slug: str | None, limite: int, deslocamento: int
) -> tuple[Sequence[Consumidor], int]:
    """Página de consumidores (só a plataforma lê), do mais antigo para o mais novo, e o total."""
    filtro = [Consumidor.slug == slug] if slug else []
    total = await sessao.scalar(select(func.count()).select_from(Consumidor).where(*filtro))
    pagina = await sessao.scalars(
        select(Consumidor)
        .where(*filtro)
        .order_by(Consumidor.created_at, Consumidor.id)
        .limit(limite)
        .offset(deslocamento)
    )
    return pagina.all(), total or 0


def _do_servico(servico_id: uuid.UUID | None) -> list[ColumnElement[bool]]:
    """O alcance de quem administra. Nulo = a plataforma, sem limite."""
    return [] if servico_id is None else [Consumidor.servico_id == servico_id]


async def travar_consumidor(
    sessao: AsyncSession, consumidor_id: uuid.UUID, *, servico_id: uuid.UUID | None = None
) -> Consumidor:
    """Relido e só desta transação até o fim. De fora do alcance do serviço é como inexistente, e nem chega a ser travado.

    Toda emissão de credencial do consumidor passa por esta trava: quem as encerra (`app.consumidores.encerramento`) não deixa
    nenhuma para trás.
    """
    consumidor = await sessao.scalar(
        select(Consumidor)
        .where(Consumidor.id == consumidor_id, *_do_servico(servico_id))
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if consumidor is None:
        raise RecursoNaoEncontrado("consumidor não encontrado")
    return consumidor


async def emitir_credencial(
    sessao: AsyncSession,
    consumidor_id: uuid.UUID,
    *,
    nome: str,
    escopos: Sequence[str],
    dias_validade: int | None,
    origem: str | None = None,
) -> tuple[CredencialConsumidor, str]:
    """Nova credencial do consumidor. Guarda só o SHA-256; a chave em claro só existe no retorno. `origem`: o que a emite
    (`app.consumidores.origem`)."""
    chave, prefixo, chave_hash = gerar_api_key(PREFIXO_CHAVE_CONSUMIDOR)
    credencial = CredencialConsumidor(
        consumidor_id=consumidor_id,
        nome=nome,
        prefixo=prefixo,
        chave_hash=chave_hash,
        escopos=list(escopos),
        expira_em=_expiracao(dias_validade),
        origem=origem,
    )
    sessao.add(credencial)
    await sessao.flush()
    return credencial, chave


async def autenticar(sessao: AsyncSession, chave: str, *, travar: bool = False) -> AcessoConsumidor:
    """Resolve consumidor e credencial pela chave. Busca pelo hash (índice único): a comparação do segredo é a
    igualdade de SHA-256 de 256 bits no banco, que não vaza prefixo por tempo como `==` sobre a chave vazaria. `travar`: o
    consumidor e a credencial, nesta ordem, relidos e só desta transação até o fim."""
    if not chave.startswith(PREFIXO_CHAVE_CONSUMIDOR) or len(chave) < 16:
        raise CredencialInvalida("formato")
    consulta = (
        select(CredencialConsumidor, Consumidor)
        .join(Consumidor, Consumidor.id == CredencialConsumidor.consumidor_id)
        .where(CredencialConsumidor.chave_hash == hash_api_key(chave))
        .execution_options(populate_existing=True)
    )
    if travar:
        # Em duas instruções: a segunda já lê o que gravou quem segurava o consumidor.
        await sessao.execute(
            select(Consumidor.id)
            .join(CredencialConsumidor, CredencialConsumidor.consumidor_id == Consumidor.id)
            .where(CredencialConsumidor.chave_hash == hash_api_key(chave))
            .with_for_update(key_share=True, of=Consumidor)
        )
        consulta = consulta.with_for_update(key_share=True, of=CredencialConsumidor)
    linha = (await sessao.execute(consulta)).first()
    if linha is None:
        raise CredencialInvalida("desconhecida")
    credencial, consumidor = linha
    if credencial.revogada_em is not None:
        raise CredencialInvalida("revogada")
    if credencial.expira_em is not None and credencial.expira_em <= datetime.now(UTC):
        raise CredencialInvalida("expirada")
    if consumidor.status != StatusConsumidor.ATIVO:
        raise CredencialInvalida("consumidor_suspenso")
    return AcessoConsumidor(consumidor=consumidor, credencial=credencial)


async def marcar_primeiro_uso(sessao: AsyncSession, credencial: CredencialConsumidor) -> bool:
    """`False`: outra transação mudou a credencial desde a leitura (marcou o uso ou a revogou), e quem chama a confere de novo."""
    return (
        await sessao.scalar(
            update(CredencialConsumidor)
            .where(
                CredencialConsumidor.id == credencial.id,
                CredencialConsumidor.primeiro_uso_em.is_(None),
                CredencialConsumidor.revogada_em.is_(None),
            )
            .values(primeiro_uso_em=func.now())
            .returning(CredencialConsumidor.id)
        )
        is not None
    )


async def listar_credenciais(
    sessao: AsyncSession, consumidor_id: uuid.UUID
) -> Sequence[CredencialConsumidor]:
    return (
        (
            await sessao.execute(
                select(CredencialConsumidor)
                .where(CredencialConsumidor.consumidor_id == consumidor_id)
                .order_by(CredencialConsumidor.created_at, CredencialConsumidor.id)
            )
        )
        .scalars()
        .all()
    )


def anular(credencial: CredencialConsumidor) -> None:
    """O hash vira aleatório: a chave deixa de casar em qualquer busca. Com a linha travada ou de quem chama."""
    credencial.revogada_em = datetime.now(UTC)
    credencial.chave_hash = hash_api_key(uuid.uuid4().hex + uuid.uuid4().hex)


async def revogar_credencial(
    sessao: AsyncSession, consumidor_id: uuid.UUID, credencial_id: uuid.UUID
) -> CredencialConsumidor:
    """Revoga credencial **do próprio** consumidor. Repetir não muda nada."""
    credencial = await sessao.scalar(
        select(CredencialConsumidor).where(
            CredencialConsumidor.id == credencial_id,
            CredencialConsumidor.consumidor_id == consumidor_id,
        )
    )
    if credencial is None:
        raise RecursoNaoEncontrado("credencial não encontrada")
    if credencial.revogada_em is None:
        anular(credencial)
        await sessao.flush()
    return credencial


# ---------------------------------------------------------------------------
# Tenants e hierarquia
# ---------------------------------------------------------------------------


def vinculo_vigente() -> ColumnElement[bool]:
    """Vínculo que vale agora: não revogado e dentro do prazo (ADR 0025). Um lugar só, usado em todo filtro.

    O prazo é comparado com o relógio do banco (`now()`), o mesmo da revogação: vencer é revogar sem ato.
    """
    return and_(
        VinculoConsumidor.revogado_em.is_(None),
        or_(VinculoConsumidor.expira_em.is_(None), VinculoConsumidor.expira_em > func.now()),
    )


def _alcancaveis(
    consumidor_id: uuid.UUID, *do_vinculo: ColumnElement[bool]
) -> Select[Tenant, bool]:
    """Tenants que o consumidor alcança, com `True` quando é o dono. O filtro de consumidor está **no SQL**.

    `do_vinculo`: o que mais o vínculo precisa ter para valer.
    """
    vinculo_ativo = (
        select(VinculoConsumidor.id)
        .where(
            VinculoConsumidor.tenant_id == Tenant.id,
            VinculoConsumidor.consumidor_id == consumidor_id,
            vinculo_vigente(),
            *do_vinculo,
        )
        .exists()
    )
    return select(Tenant, Tenant.consumidor_id == consumidor_id).where(
        or_(Tenant.consumidor_id == consumidor_id, vinculo_ativo)
    )


async def criar_tenant(
    sessao: AsyncSession,
    credencial: CredencialConsumidor,
    dados: TenantCreate,
    *,
    escopos: Sequence[str],
    dias_validade: int | None,
) -> tuple[Tenant, str, str | None]:
    """Tenant novo do consumidor da credencial (dono). A chave nasce com os escopos do pedido e nunca vive mais que ela."""
    expira_em = tenant_service.limitar_a_credencial(
        None, credencial.expira_em, escopos=(), expira_em=_expiracao(dias_validade)
    )
    return await tenant_service.criar_tenant(
        sessao,
        dados,
        consumidor_id=credencial.consumidor_id,
        escopos=list(dict.fromkeys(escopos)),
        expira_em=expira_em,
        origem=origens.da_credencial(credencial.id),
    )


async def listar_tenants(
    sessao: AsyncSession,
    consumidor_id: uuid.UUID,
    *,
    slug: str | None = None,
    limite: int | None = None,
    deslocamento: int = 0,
) -> list[tuple[Tenant, Relacao]]:
    consulta = _alcancaveis(consumidor_id).order_by(Tenant.created_at, Tenant.id)
    if slug is not None:
        consulta = consulta.where(Tenant.slug == slug)
    linhas = (await sessao.execute(consulta.limit(limite).offset(deslocamento))).all()
    return [(tenant, Relacao.DONO if dono else Relacao.VINCULADO) for tenant, dono in linhas]


async def tenant_acessivel(
    sessao: AsyncSession, consumidor_id: uuid.UUID, tenant_id: uuid.UUID
) -> tuple[Tenant, Relacao]:
    """O tenant, se o consumidor é dono ou vinculado ativo; senão `RecursoNaoEncontrado`."""
    linha = (
        await sessao.execute(_alcancaveis(consumidor_id).where(Tenant.id == tenant_id))
    ).first()
    if linha is None:
        raise RecursoNaoEncontrado("tenant não encontrado")
    tenant, dono = linha
    return tenant, Relacao.DONO if dono else Relacao.VINCULADO


async def tenants_com_leitura(
    sessao: AsyncSession,
    consumidor_id: uuid.UUID,
    *,
    tenant_id: uuid.UUID | None = None,
    limite: int,
    depois_de: tuple[datetime, uuid.UUID] | None = None,
) -> list[tuple[Tenant, Relacao]]:
    """Os tenants que o consumidor é dono ou a que está vinculado **com leitura**. O acesso delegado (o do contador)
    fica de fora: ele só alcança a exportação, recortada por documento, direção e período.

    `tenant_id` que não está entre eles é `RecursoNaoEncontrado`, igual para o alheio e o inexistente.
    """
    consulta = _alcancaveis(
        consumidor_id,
        VinculoConsumidor.escopos.contains(["leitura"]),
        VinculoConsumidor.delegacao.is_(None),
    ).order_by(Tenant.created_at, Tenant.id)
    if tenant_id is not None:
        consulta = consulta.where(Tenant.id == tenant_id)
    if depois_de is not None:
        # Por posição, não por contagem: a empresa que sai entre duas páginas não faz outra ser pulada.
        consulta = consulta.where(tuple_(Tenant.created_at, Tenant.id) > depois_de)
    linhas = (await sessao.execute(consulta.limit(limite))).all()
    if tenant_id is not None and not linhas:
        raise RecursoNaoEncontrado("tenant não encontrado")
    return [(tenant, Relacao.DONO if dono else Relacao.VINCULADO) for tenant, dono in linhas]


async def empresa_do_dono(
    sessao: AsyncSession, consumidor_id: uuid.UUID, tenant_id: uuid.UUID
) -> Tenant:
    """O tenant, só para o dono. Vinculado, alheio e inexistente têm a mesma resposta: as chaves da empresa não são
    assunto de quem não é o dono, nem para saber que existem."""
    tenant = await sessao.scalar(
        select(Tenant).where(Tenant.id == tenant_id, Tenant.consumidor_id == consumidor_id)
    )
    if tenant is None:
        raise RecursoNaoEncontrado("tenant não encontrado")
    return tenant


async def tenant_administrado(
    sessao: AsyncSession, tenant_id: uuid.UUID, *, servico_id: uuid.UUID, travar: bool = False
) -> None:
    """Confere que o serviço administra o consumidor **dono** da empresa; vinculada, alheia e inexistente são
    `RecursoNaoEncontrado`. `travar`: e que continua assim até o fim da transação."""
    consulta = (
        select(Consumidor.id)
        .join(Tenant, Tenant.consumidor_id == Consumidor.id)
        .where(Tenant.id == tenant_id, *_do_servico(servico_id))
    )
    if travar:
        consulta = consulta.with_for_update(key_share=True, of=Consumidor)
    if await sessao.scalar(consulta) is None:
        raise RecursoNaoEncontrado("tenant não encontrado")


async def _tenant_do_dono(
    sessao: AsyncSession, consumidor_id: uuid.UUID, tenant_id: uuid.UUID
) -> Tenant:
    tenant, relacao = await tenant_acessivel(sessao, consumidor_id, tenant_id)
    if relacao is not Relacao.DONO:
        raise SomenteDono("só o consumidor dono do tenant altera a hierarquia")
    return tenant


async def criar_empresa(
    sessao: AsyncSession,
    consumidor_id: uuid.UUID,
    tenant_id: uuid.UUID,
    *,
    cnpj_raiz: str,
    nome: str,
    reconferir: Reconferir,
) -> Empresa:
    tenant = await _tenant_do_dono(sessao, consumidor_id, tenant_id)
    await reconferir()
    empresa = Empresa(tenant_id=tenant.id, cnpj_raiz=cnpj_raiz, nome=nome)
    try:
        async with sessao.begin_nested():
            sessao.add(empresa)
            await sessao.flush()
    except IntegrityError as exc:
        raise Conflito("já existe empresa com este CNPJ raiz no tenant") from exc
    return empresa


async def listar_empresas(
    sessao: AsyncSession, consumidor_id: uuid.UUID, tenant_id: uuid.UUID
) -> Sequence[Empresa]:
    tenant, _ = await tenant_acessivel(sessao, consumidor_id, tenant_id)
    return (
        (
            await sessao.execute(
                select(Empresa)
                .where(Empresa.tenant_id == tenant.id)
                .order_by(Empresa.cnpj_raiz, Empresa.id)
            )
        )
        .scalars()
        .all()
    )


async def obter_empresa(
    sessao: AsyncSession, consumidor_id: uuid.UUID, tenant_id: uuid.UUID, empresa_id: uuid.UUID
) -> Empresa:
    tenant, _ = await tenant_acessivel(sessao, consumidor_id, tenant_id)
    empresa = await sessao.scalar(
        select(Empresa).where(Empresa.id == empresa_id, Empresa.tenant_id == tenant.id)
    )
    if empresa is None:
        raise RecursoNaoEncontrado("empresa não encontrada")
    return empresa


async def criar_estabelecimento(
    sessao: AsyncSession,
    consumidor_id: uuid.UUID,
    tenant_id: uuid.UUID,
    empresa_id: uuid.UUID,
    *,
    cnpj: str,
    nome: str | None,
    uf: str | None,
    reconferir: Reconferir,
) -> Estabelecimento:
    await _tenant_do_dono(sessao, consumidor_id, tenant_id)
    empresa = await obter_empresa(sessao, consumidor_id, tenant_id, empresa_id)
    if not cnpj.startswith(empresa.cnpj_raiz):
        raise Conflito("o CNPJ do estabelecimento não pertence à raiz da empresa")
    await reconferir()
    estabelecimento = Estabelecimento(
        tenant_id=empresa.tenant_id, empresa_id=empresa.id, cnpj=cnpj, nome=nome, uf=uf
    )
    try:
        async with sessao.begin_nested():
            sessao.add(estabelecimento)
            await sessao.flush()
    except IntegrityError as exc:
        raise Conflito("já existe estabelecimento com este CNPJ no tenant") from exc
    return estabelecimento


def _consulta_estabelecimentos(tenant_id: uuid.UUID, empresa_id: uuid.UUID) -> Select:
    return select(Estabelecimento).where(
        Estabelecimento.tenant_id == tenant_id, Estabelecimento.empresa_id == empresa_id
    )


async def listar_estabelecimentos(
    sessao: AsyncSession, consumidor_id: uuid.UUID, tenant_id: uuid.UUID, empresa_id: uuid.UUID
) -> Sequence[Estabelecimento]:
    empresa = await obter_empresa(sessao, consumidor_id, tenant_id, empresa_id)
    consulta = _consulta_estabelecimentos(empresa.tenant_id, empresa.id)
    return (
        (await sessao.execute(consulta.order_by(Estabelecimento.cnpj, Estabelecimento.id)))
        .scalars()
        .all()
    )


async def obter_estabelecimento(
    sessao: AsyncSession,
    consumidor_id: uuid.UUID,
    tenant_id: uuid.UUID,
    empresa_id: uuid.UUID,
    estabelecimento_id: uuid.UUID,
) -> Estabelecimento:
    empresa = await obter_empresa(sessao, consumidor_id, tenant_id, empresa_id)
    estabelecimento = await sessao.scalar(
        _consulta_estabelecimentos(empresa.tenant_id, empresa.id).where(
            Estabelecimento.id == estabelecimento_id
        )
    )
    if estabelecimento is None:
        raise RecursoNaoEncontrado("estabelecimento não encontrado")
    return estabelecimento


# ---------------------------------------------------------------------------
# Vínculos
# ---------------------------------------------------------------------------


async def autorizar_vinculo(
    sessao: AsyncSession,
    tenant: Tenant,
    *,
    consumidor_slug: str,
    escopos: Sequence[str],
    autorizado_por: str,
    expira_em: datetime | None = None,
    delegacao: dict[str, Any] | None = None,
) -> VinculoConsumidor:
    """O **tenant** autoriza outro consumidor a operar sobre ele. Credencial só sai depois, para o consumidor.

    `delegacao` faz do vínculo um acesso delegado de leitura e exportação (ADR 0025); `expira_em` é o prazo. Vale o
    limite da chave que autoriza (`limitar_a_credencial`): ela não concede escopo nem tempo que não tem.

    Identificador que nenhum consumidor tem é gravado como autorização que não dá acesso a ninguém
    (`VinculoConsumidor.consumidor_slug`) e se comporta como as outras: o tenant não consulta por aqui o cadastro de
    consumidores da plataforma.

    `tenant` chega travado e reconferido (`deps.tenant_reconferido`).
    """
    expira_em = tenant_service.limitar_a_credencial(
        tenant.api_key_escopos,
        tenant.api_key_expira_em,
        # A chave de tenant não tem `exportacao`: quem exporta com ela é a `emissao` (`ESCOPOS_ALTERNATIVOS`).
        escopos=["emissao" if escopo == "exportacao" else escopo for escopo in escopos],
        expira_em=expira_em,
    )
    consumidor = await sessao.scalar(select(Consumidor).where(Consumidor.slug == consumidor_slug))
    if consumidor is not None and consumidor.id == tenant.consumidor_id:
        raise Conflito("o consumidor dono já opera este tenant; vínculo é para outro consumidor")
    do_mesmo = VinculoConsumidor.consumidor_slug == consumidor_slug
    if consumidor is not None:
        do_mesmo = or_(do_mesmo, VinculoConsumidor.consumidor_id == consumidor.id)
    # O vencido já não autentica, mas sem `revogado_em` ainda ocupa a vaga única do par: a nova autorização o encerra.
    await sessao.execute(
        update(VinculoConsumidor)
        .where(
            do_mesmo,
            VinculoConsumidor.tenant_id == tenant.id,
            VinculoConsumidor.revogado_em.is_(None),
            VinculoConsumidor.expira_em <= func.now(),
        )
        .values(revogado_em=func.now(), chave_hash=None)
    )
    repetido = Conflito(
        "já existe vínculo ativo com este consumidor; revogue antes de autorizar outro"
    )
    # O índice único guarda cada caso; aqui, a autorização gravada antes de o consumidor existir ainda ocupa a vaga dele.
    if await sessao.scalar(
        select(VinculoConsumidor.id).where(
            do_mesmo, VinculoConsumidor.tenant_id == tenant.id, vinculo_vigente()
        )
    ):
        raise repetido
    vinculo = VinculoConsumidor(
        consumidor_id=consumidor.id if consumidor else None,
        consumidor_slug=None if consumidor else consumidor_slug,
        tenant_id=tenant.id,
        escopos=list(escopos),
        autorizado_por=autorizado_por,
        autorizacao_origem=tenant.api_key_origem,
        expira_em=expira_em,
        delegacao=delegacao,
    )
    try:
        async with sessao.begin_nested():
            sessao.add(vinculo)
            await sessao.flush()
    except IntegrityError as exc:
        raise repetido from exc
    return vinculo


async def listar_vinculos_do_tenant(
    sessao: AsyncSession, tenant_id: uuid.UUID
) -> list[tuple[VinculoConsumidor, str]]:
    linhas = (
        await sessao.execute(
            select(
                VinculoConsumidor,
                func.coalesce(VinculoConsumidor.consumidor_slug, Consumidor.slug),
            )
            .outerjoin(Consumidor, Consumidor.id == VinculoConsumidor.consumidor_id)
            .where(VinculoConsumidor.tenant_id == tenant_id)
            .order_by(VinculoConsumidor.created_at, VinculoConsumidor.id)
        )
    ).all()
    return [(vinculo, slug) for vinculo, slug in linhas]


async def revogar_vinculo(
    sessao: AsyncSession, tenant_id: uuid.UUID, vinculo_id: uuid.UUID
) -> tuple[VinculoConsumidor, str]:
    """Revoga vínculo **deste** tenant. A credencial do vínculo deixa de casar na hora."""
    await travar_empresa(sessao, tenant_id)
    achado = next(
        (
            par
            for par in await listar_vinculos_do_tenant(sessao, tenant_id)
            if par[0].id == vinculo_id
        ),
        None,
    )
    if achado is None:
        raise RecursoNaoEncontrado("vínculo não encontrado")
    vinculo, slug = achado
    if vinculo.revogado_em is None:
        vinculo.revogado_em = datetime.now(UTC)
        vinculo.chave_hash = None
        await sessao.flush()
    return vinculo, slug


@dataclass(frozen=True, slots=True)
class AcessoRevogado:
    """O que a revogação fez. `vinculos`: os que valiam até ela, encerrados ou não conforme o pedido. `producao_retirada`: caiu
    chave que valia e tinha `producao`."""

    chaves_encerradas: int
    vinculos: list[tuple[VinculoConsumidor, str]]
    lotes_interrompidos: int
    producao_retirada: bool


async def revogar_acesso(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    ator: str,
    encerrar_vinculos: bool,
    reconferir: Reconferir | None = None,
) -> AcessoRevogado:
    """Corta toda chave da empresa e, se pedido, os vínculos vigentes, na mesma transação, e para o lote que elas deixaram na
    fila. Não espera pela trilha: quem chama confirma e então registra (`revogacao.registrar_a_parte`).

    Tenant inexistente: `ErroDeTenant`. O vínculo é credencial de outro consumidor: sem o pedido explícito, continua
    valendo e volta na resposta. `reconferir`: a credencial de quem pede; a pessoa da plataforma não tem o que reconferir.
    """
    empresa = await tenant_service.travar(sessao, tenant_id)
    if reconferir is not None:
        await reconferir()
    producao = await chaves.producao_em_vigor(sessao, empresa)
    tenant, encerradas = await tenant_service.revogar_chaves(sessao, tenant_id, ator=ator)
    # Com a empresa travada, ninguém autoriza, revoga nem emite credencial de vínculo até o fim desta transação.
    vigentes = set(
        await sessao.scalars(
            select(VinculoConsumidor.id).where(
                VinculoConsumidor.tenant_id == tenant_id, vinculo_vigente()
            )
        )
    )
    vinculos = [
        par for par in await listar_vinculos_do_tenant(sessao, tenant_id) if par[0].id in vigentes
    ]
    if encerrar_vinculos:
        for vinculo, _slug in vinculos:
            vinculo.revogado_em = datetime.now(UTC)
            vinculo.chave_hash = None
            revogacao.anotar(
                tenant,
                acao="vinculo.revogar",
                recurso_tipo="vinculo_consumidor",
                recurso_id=vinculo.id,
                ator=ator,
                resultado="revogado",
                detalhe={"escopos": ",".join(sorted(vinculo.escopos))},
            )
        await sessao.flush()
    interrompidos = await lotes.interromper(sessao, tenant, dos_vinculos=encerrar_vinculos)
    return AcessoRevogado(encerradas, vinculos, interrompidos, producao)


async def listar_vinculos_do_consumidor(
    sessao: AsyncSession, consumidor_id: uuid.UUID
) -> Sequence[VinculoConsumidor]:
    return (
        (
            await sessao.execute(
                select(VinculoConsumidor)
                .where(VinculoConsumidor.consumidor_id == consumidor_id)
                .order_by(VinculoConsumidor.created_at, VinculoConsumidor.id)
            )
        )
        .scalars()
        .all()
    )


async def emitir_credencial_de_vinculo(
    sessao: AsyncSession,
    consumidor_id: uuid.UUID,
    vinculo_id: uuid.UUID,
    *,
    reconferir: Reconferir,
    origem: str | None = None,
) -> tuple[VinculoConsumidor, str]:
    """Credencial (chave de tenant `nb_`) do consumidor vinculado. Emitir de novo invalida a anterior.

    A empresa fica travada até o commit da rota: emissões simultâneas viram fila, e a chave que vale é a da última a gravar.
    A outra resposta traz uma já substituída, como o contrato diz.
    """
    deste = (VinculoConsumidor.id == vinculo_id, VinculoConsumidor.consumidor_id == consumidor_id)
    tenant_id = await sessao.scalar(select(VinculoConsumidor.tenant_id).where(*deste))
    if tenant_id is None:
        raise RecursoNaoEncontrado("vínculo não encontrado")
    tenant = await travar_empresa(sessao, tenant_id)
    await reconferir()
    await revogacao.registrar_anotadas(sessao, tenant)
    # Só agora se lê a vigência: a revogação que chegou antes já gravou.
    vinculo = await sessao.scalar(select(VinculoConsumidor).where(*deste, vinculo_vigente()))
    if vinculo is None:
        raise RecursoNaoEncontrado("vínculo não encontrado")
    chave, prefixo, chave_hash = gerar_api_key()
    vinculo.chave_prefixo = prefixo
    vinculo.chave_hash = chave_hash
    vinculo.chave_emitida_em = datetime.now(UTC)
    vinculo.chave_origem = origem
    await sessao.flush()
    return vinculo, chave


async def vinculo_por_hash(sessao: AsyncSession, chave_hash: str) -> VinculoConsumidor | None:
    """Vínculo **ativo** dono da credencial, para a autenticação de chave de tenant."""
    return await sessao.scalar(
        select(VinculoConsumidor)
        .where(VinculoConsumidor.chave_hash == chave_hash, vinculo_vigente())
        .execution_options(populate_existing=True)
    )


# ---------------------------------------------------------------------------
# Uso e auditoria
# ---------------------------------------------------------------------------


async def registrar_uso(
    sessao: AsyncSession, consumidor_id: uuid.UUID, tenant_id: uuid.UUID | None, metodo: str
) -> None:
    """Soma uma requisição autenticada ao contador do dia. Um `INSERT .. ON CONFLICT`: atômico sob concorrência."""
    operacao = "leitura" if metodo.upper() in METODOS_DE_LEITURA else "escrita"
    comando = insert(UsoConsumidor).values(
        id=uuid.uuid4(),
        consumidor_id=consumidor_id,
        tenant_id=tenant_id,
        dia=datetime.now(UTC).date(),
        operacao=operacao,
        total=1,
    )
    await sessao.execute(
        comando.on_conflict_do_update(
            constraint="uq_uso_consumidor_chave",
            set_={"total": UsoConsumidor.total + 1, "atualizado_em": func.now()},
        )
    )


async def relatorio_uso(
    sessao: AsyncSession, consumidor_id: uuid.UUID, *, inicio: date, fim: date
) -> Sequence[UsoConsumidor]:
    return (
        (
            await sessao.execute(
                select(UsoConsumidor)
                .where(
                    UsoConsumidor.consumidor_id == consumidor_id,
                    UsoConsumidor.dia >= inicio,
                    UsoConsumidor.dia <= fim,
                )
                .order_by(UsoConsumidor.dia, UsoConsumidor.tenant_id, UsoConsumidor.operacao)
            )
        )
        .scalars()
        .all()
    )


async def auditoria(
    sessao: AsyncSession, consumidor_id: uuid.UUID, *, limite: int
) -> Sequence[AuditoriaEvento]:
    """Eventos da trilha atribuídos a **este** consumidor, do mais novo para o mais antigo."""
    return (
        (
            await sessao.execute(
                select(AuditoriaEvento)
                .where(AuditoriaEvento.consumidor_id == consumidor_id)
                .order_by(AuditoriaEvento.criado_em.desc(), AuditoriaEvento.id)
                .limit(limite)
            )
        )
        .scalars()
        .all()
    )
