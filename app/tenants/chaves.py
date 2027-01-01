"""Chaves adicionais da empresa: criar, listar, revogar e a sobreposição da principal trocada.

Toda função recebe o `tenant_id` e filtra por ele. Quem pode pedir é da rota: o consumidor dono
(`consumidores.service.empresa_do_dono`) ou a plataforma. Nenhuma chave de empresa chega aqui.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import get_settings
from app.core.security import gerar_api_key, hash_api_key
from app.core.transmissao import exigir_escopo_de_emissao
from app.db.empresa_travada import Reconferir, travar_empresa
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.tenant import ChaveDeTenant, Tenant
from app.tenants import revogacao

NOME_DA_ANTERIOR = "principal anterior"
ACAO_REVOGAR = "tenant.chave.revogar"


class ChaveNaoEncontrada(Exception):
    """A empresa não tem esta chave: inexistente ou de outra, a resposta é a mesma."""


async def criar(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    nome: str,
    escopos: Sequence[str],
    expira_em: datetime | None,
    ator: str,
    reconferir: Reconferir | None = None,
    origem: str | None = None,
) -> tuple[ChaveDeTenant, str]:
    """Chave nova, sem tocar em nenhuma outra. Em claro, só no retorno. Com a empresa no teto, `CHAVES_LIMITE`."""
    # A empresa travada põe em fila a criação simultânea (o teto não é furado) e a revogação do acesso.
    await revogacao.travar_para_chave_nova(sessao, tenant_id, reconferir)
    await _exigir_vaga(sessao, tenant_id, anteriores=False)
    valor, prefixo, chave_hash = gerar_api_key()
    chave = ChaveDeTenant(
        tenant_id=tenant_id,
        nome=nome,
        prefixo=prefixo,
        chave_hash=chave_hash,
        escopos=list(dict.fromkeys(escopos)),
        expira_em=expira_em,
        origem=origem,
    )
    sessao.add(chave)
    await sessao.flush()
    await _na_trilha(sessao, chave, acao="tenant.chave.criar", antes="inexistente", ator=ator)
    return chave, valor


async def _exigir_vaga(sessao: AsyncSession, tenant_id: uuid.UUID, *, anteriores: bool) -> None:
    """Teto de chaves em vigor. As anteriores contam à parte: a sobreposição não ocupa a vaga de uma adicional."""
    teto = get_settings().chaves_ativas_por_empresa
    em_vigor = await sessao.scalar(
        select(func.count())
        .select_from(ChaveDeTenant)
        .where(_em_vigor(tenant_id), ChaveDeTenant.principal_anterior.is_(anteriores))
    )
    if (em_vigor or 0) >= teto:
        raise ErroDeCliente(
            CodigoErro.CHAVES_LIMITE,
            detalhe=(
                f"já há {teto} principais anteriores em sobreposição: revogue uma ou troque sem sobreposição"
                if anteriores
                else f"a empresa já tem {teto} chaves adicionais em vigor"
            ),
        )


async def listar(sessao: AsyncSession, tenant_id: uuid.UUID) -> Sequence[ChaveDeTenant]:
    return (
        await sessao.scalars(
            select(ChaveDeTenant)
            .where(ChaveDeTenant.tenant_id == tenant_id)
            .order_by(ChaveDeTenant.created_at, ChaveDeTenant.id)
        )
    ).all()


def anular(chave: ChaveDeTenant) -> None:
    """Com a linha travada. O registro na trilha é de quem chama."""
    chave.revogada_em = datetime.now(UTC)
    chave.chave_hash = hash_api_key(uuid.uuid4().hex + uuid.uuid4().hex)


async def revogar(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    chave_id: uuid.UUID,
    *,
    ator: str,
    reconferir: Reconferir | None = None,
) -> ChaveDeTenant:
    """Revoga só esta. O hash vira aleatório: ela deixa de casar em qualquer busca. Repetir não muda nada.

    A principal anterior que outra troca já encerrou ganha só a trilha do pedido, que para o que ela confirmou
    (`revogada_a_pedido`). `reconferir` é de quem pede com credencial do consumidor."""
    await travar_empresa(sessao, tenant_id)
    if reconferir is not None:
        await reconferir()
    chave = await sessao.scalar(
        select(ChaveDeTenant)
        .where(ChaveDeTenant.id == chave_id, ChaveDeTenant.tenant_id == tenant_id)
        .with_for_update()
    )
    if chave is None:
        raise ChaveNaoEncontrada
    if chave.revogada_em is None:
        anular(chave)
        await sessao.flush()
        await revogacao_na_trilha(sessao, chave, ator=ator)
    elif chave.principal_anterior and not await revogada_a_pedido(sessao, chave):
        await _na_trilha(sessao, chave, acao=ACAO_REVOGAR, antes="revogada", ator=ator)
    return chave


async def revogacao_na_trilha(sessao: AsyncSession, chave: ChaveDeTenant, *, ator: str) -> None:
    await _na_trilha(sessao, chave, acao=ACAO_REVOGAR, antes="ativa", ator=ator)


async def _na_trilha(
    sessao: AsyncSession, chave: ChaveDeTenant, *, acao: str, antes: str, ator: str
) -> None:
    await auditoria.registrar(
        sessao,
        acao=acao,
        recurso_tipo="chave_tenant",
        recurso_id=str(chave.id),
        tenant_id=chave.tenant_id,
        ator=ator,
        resultado="revogada" if chave.revogada_em else "criada",
        detalhe=_detalhe(chave, antes=antes),
    )


def _detalhe(chave: ChaveDeTenant, *, antes: str) -> dict[str, str]:
    """Situação antes e depois, escopos e prazo. O nome é texto livre de quem criou e fica fora."""
    return {
        "prefixo_novo": chave.prefixo,
        "status_anterior": antes,
        "status_novo": "revogada" if chave.revogada_em else "ativa",
        "escopos": "sem restrição" if chave.escopos is None else ", ".join(chave.escopos),
        "expira_em": chave.expira_em.isoformat() if chave.expira_em else "sem prazo",
    }


async def por_hash(sessao: AsyncSession, chave_hash: str) -> ChaveDeTenant | None:
    """A chave não revogada com este hash, vencida ou não: quem autentica diz ao portador que ela venceu."""
    return await sessao.scalar(
        select(ChaveDeTenant)
        .where(ChaveDeTenant.chave_hash == chave_hash, ChaveDeTenant.revogada_em.is_(None))
        .execution_options(populate_existing=True)
    )


def _em_vigor(tenant_id: uuid.UUID) -> ColumnElement[bool]:
    return and_(
        ChaveDeTenant.tenant_id == tenant_id,
        ChaveDeTenant.revogada_em.is_(None),
        or_(ChaveDeTenant.expira_em.is_(None), ChaveDeTenant.expira_em > datetime.now(UTC)),
    )


def adicional_em_vigor(chave: ChaveDeTenant) -> bool:
    """A regra de `_em_vigor` para a linha já lida."""
    prazo = chave.expira_em
    return chave.revogada_em is None and (prazo is None or prazo > datetime.now(UTC))


def principal_em_vigor(tenant: Tenant) -> bool:
    prazo = tenant.api_key_expira_em
    return tenant.api_key_revogada_em is None and (prazo is None or prazo > datetime.now(UTC))


async def producao_em_vigor(sessao: AsyncSession, tenant: Tenant) -> bool:
    """Alguma chave da empresa que vale agora tem `producao`: a principal ou a anterior, em sobreposição. Com a empresa travada."""
    if principal_em_vigor(tenant) and "producao" in (tenant.api_key_escopos or ()):
        return True
    return bool(
        await sessao.scalar(
            select(
                exists().where(_em_vigor(tenant.id), ChaveDeTenant.escopos.contains(["producao"]))
            )
        )
    )


async def revogada_a_pedido(sessao: AsyncSession, chave: ChaveDeTenant) -> bool:
    """Alguém mandou revogar esta chave? A principal anterior também cai no fim da sobreposição (`encerrar_anteriores`), e a
    linha fica igual: só a revogação pedida passa pela trilha, na mesma transação."""
    return chave.revogada_em is not None and bool(
        await sessao.scalar(
            select(
                exists().where(
                    AuditoriaEvento.tenant_id == chave.tenant_id,
                    AuditoriaEvento.acao == ACAO_REVOGAR,
                    AuditoriaEvento.recurso_id == str(chave.id),
                )
            )
        )
    )


async def encerrar_anteriores(sessao: AsyncSession, tenant_id: uuid.UUID) -> None:
    """Fim da sobreposição de toda principal anterior: troca sem sobreposição e revogação valem para ela também."""
    anteriores = await sessao.scalars(
        select(ChaveDeTenant).where(_em_vigor(tenant_id), ChaveDeTenant.principal_anterior)
    )
    for anterior in anteriores:
        anular(anterior)
    await sessao.flush()


async def encerrar_todas(sessao: AsyncSession, tenant: Tenant, *, ator: str) -> int:
    """Revoga toda chave em vigor da empresa além da principal, adicionais e anteriores, cada uma anotada para a trilha."""
    vivas = (await sessao.scalars(select(ChaveDeTenant).where(_em_vigor(tenant.id)))).all()
    for chave in vivas:
        anular(chave)
        revogacao.anotar(
            tenant,
            acao=ACAO_REVOGAR,
            recurso_tipo="chave_tenant",
            recurso_id=chave.id,
            ator=ator,
            resultado="revogada",
            detalhe=_detalhe(chave, antes="ativa"),
        )
    await sessao.flush()
    return len(vivas)


async def manter_anterior(
    sessao: AsyncSession, tenant: Tenant, *, ate: datetime
) -> datetime | None:
    """A principal de agora, antes de ser trocada, continua valendo até `ate` ou até o prazo dela, o que vier antes.

    Chave que já não vale (vencida ou revogada) não volta: devolve `None`.
    """
    if not principal_em_vigor(tenant):
        return None
    if tenant.api_key_expira_em is not None:
        ate = min(ate, tenant.api_key_expira_em)
    await _exigir_vaga(sessao, tenant.id, anteriores=True)
    sessao.add(
        ChaveDeTenant(
            tenant_id=tenant.id,
            nome=NOME_DA_ANTERIOR,
            prefixo=tenant.api_key_prefix,
            chave_hash=tenant.api_key_hash,
            escopos=tenant.api_key_escopos,
            expira_em=ate,
            principal_anterior=True,
            origem=tenant.api_key_origem,
        )
    )
    return ate


async def exigir_emissao_da_empresa(sessao: AsyncSession, tenant: Tenant) -> None:
    """A trava de escopo do worker, que transmite sem chave na mão: a principal da empresa tem `emissao` ou, senão, alguma
    adicional em vigor tem.

    Da principal só se olham os escopos, como sempre foi. A adicional vale porque a nota emitida em contingência por ela tem
    prazo legal para chegar ao autorizador, e a principal pode ser só de leitura.
    """
    if "emissao" in (tenant.api_key_escopos or []):
        return
    adicional = await sessao.scalar(
        select(ChaveDeTenant.id)
        .where(_em_vigor(tenant.id), ChaveDeTenant.escopos.contains(["emissao"]))
        .limit(1)
    )
    if adicional is None:
        exigir_escopo_de_emissao(tenant)


__all__ = [
    "ChaveNaoEncontrada",
    "adicional_em_vigor",
    "anular",
    "criar",
    "encerrar_anteriores",
    "encerrar_todas",
    "exigir_emissao_da_empresa",
    "listar",
    "manter_anterior",
    "por_hash",
    "principal_em_vigor",
    "producao_em_vigor",
    "revogacao_na_trilha",
    "revogada_a_pedido",
    "revogar",
]
