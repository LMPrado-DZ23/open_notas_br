"""Chaves adicionais da empresa: criar, listar, revogar e a sobreposição da principal trocada.

Toda função recebe o `tenant_id` e filtra por ele. Quem pode pedir é da rota: o consumidor dono (`service.tenant_do_dono`) ou
a plataforma. Nenhuma chave de empresa chega aqui.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auditoria
from app.core.security import gerar_api_key, hash_api_key
from app.core.transmissao import exigir_escopo_de_emissao
from app.db.models.tenant import ChaveDeTenant, Tenant

NOME_DA_ANTERIOR = "principal anterior"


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
) -> tuple[ChaveDeTenant, str]:
    """Chave nova, sem tocar em nenhuma outra. Em claro, só no retorno."""
    valor, prefixo, chave_hash = gerar_api_key()
    chave = ChaveDeTenant(
        tenant_id=tenant_id,
        nome=nome,
        prefixo=prefixo,
        chave_hash=chave_hash,
        escopos=list(dict.fromkeys(escopos)),
        expira_em=expira_em,
    )
    sessao.add(chave)
    await sessao.flush()
    await _na_trilha(sessao, chave, acao="tenant.chave.criar", antes="inexistente", ator=ator)
    return chave, valor


async def listar(sessao: AsyncSession, tenant_id: uuid.UUID) -> Sequence[ChaveDeTenant]:
    return (
        await sessao.scalars(
            select(ChaveDeTenant)
            .where(ChaveDeTenant.tenant_id == tenant_id)
            .order_by(ChaveDeTenant.created_at, ChaveDeTenant.id)
        )
    ).all()


def _revogar(chave: ChaveDeTenant) -> None:
    chave.revogada_em = datetime.now(UTC)
    chave.chave_hash = hash_api_key(uuid.uuid4().hex + uuid.uuid4().hex)


async def revogar(
    sessao: AsyncSession, tenant_id: uuid.UUID, chave_id: uuid.UUID, *, ator: str
) -> ChaveDeTenant:
    """Revoga só esta. O hash vira aleatório: ela deixa de casar em qualquer busca. Repetir não muda nada."""
    # A empresa primeiro, como na troca da principal: as duas mexem na anterior, e a ordem única evita o impasse.
    await sessao.execute(select(Tenant.id).where(Tenant.id == tenant_id).with_for_update())
    chave = await sessao.scalar(
        select(ChaveDeTenant)
        .where(ChaveDeTenant.id == chave_id, ChaveDeTenant.tenant_id == tenant_id)
        .with_for_update()
    )
    if chave is None:
        raise ChaveNaoEncontrada
    if chave.revogada_em is None:
        _revogar(chave)
        await sessao.flush()
        await _na_trilha(sessao, chave, acao="tenant.chave.revogar", antes="ativa", ator=ator)
    return chave


async def _na_trilha(
    sessao: AsyncSession, chave: ChaveDeTenant, *, acao: str, antes: str, ator: str
) -> None:
    """Situação antes e depois, escopos e prazo. O nome é texto livre de quem criou e fica fora."""
    await auditoria.registrar(
        sessao,
        acao=acao,
        recurso_tipo="chave_tenant",
        recurso_id=str(chave.id),
        tenant_id=chave.tenant_id,
        ator=ator,
        resultado="revogada" if chave.revogada_em else "criada",
        detalhe={
            "prefixo_novo": chave.prefixo,
            "status_anterior": antes,
            "status_novo": "revogada" if chave.revogada_em else "ativa",
            "escopos": "sem restrição" if chave.escopos is None else ", ".join(chave.escopos),
            "expira_em": chave.expira_em.isoformat() if chave.expira_em else "sem prazo",
        },
    )


async def por_hash(sessao: AsyncSession, chave_hash: str) -> ChaveDeTenant | None:
    """A chave não revogada com este hash, vencida ou não: quem autentica diz ao portador que ela venceu."""
    return await sessao.scalar(
        select(ChaveDeTenant).where(
            ChaveDeTenant.chave_hash == chave_hash, ChaveDeTenant.revogada_em.is_(None)
        )
    )


def _em_vigor(tenant_id: uuid.UUID) -> ColumnElement[bool]:
    return and_(
        ChaveDeTenant.tenant_id == tenant_id,
        ChaveDeTenant.revogada_em.is_(None),
        or_(ChaveDeTenant.expira_em.is_(None), ChaveDeTenant.expira_em > datetime.now(UTC)),
    )


async def encerrar_anteriores(sessao: AsyncSession, tenant_id: uuid.UUID) -> None:
    """Fim da sobreposição de toda principal anterior: troca sem sobreposição e revogação valem para ela também."""
    anteriores = await sessao.scalars(
        select(ChaveDeTenant).where(_em_vigor(tenant_id), ChaveDeTenant.principal_anterior)
    )
    for anterior in anteriores:
        _revogar(anterior)
    await sessao.flush()


def manter_anterior(sessao: AsyncSession, tenant: Tenant, *, ate: datetime) -> datetime | None:
    """A principal de agora, antes de ser trocada, continua valendo até `ate` ou até o prazo dela, o que vier antes.

    Chave que já não vale (vencida ou revogada) não volta: devolve `None`.
    """
    if tenant.api_key_expira_em is not None:
        ate = min(ate, tenant.api_key_expira_em)
    if tenant.api_key_revogada_em is not None or ate <= datetime.now(UTC):
        return None
    sessao.add(
        ChaveDeTenant(
            tenant_id=tenant.id,
            nome=NOME_DA_ANTERIOR,
            prefixo=tenant.api_key_prefix,
            chave_hash=tenant.api_key_hash,
            escopos=tenant.api_key_escopos,
            expira_em=ate,
            principal_anterior=True,
        )
    )
    return ate


async def exigir_emissao_da_empresa(sessao: AsyncSession, tenant: Tenant) -> None:
    """A trava de escopo do worker, que transmite sem chave na mão: alguma chave em vigor da empresa precisa de `emissao`.

    Basta a principal. Sem ela, vale uma adicional: a nota emitida em contingência por essa chave tem prazo legal para
    chegar ao autorizador, e a principal pode ser só de leitura.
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
    "criar",
    "encerrar_anteriores",
    "exigir_emissao_da_empresa",
    "listar",
    "manter_anterior",
    "por_hash",
    "revogar",
]
