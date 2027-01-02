"""Serviço, chaves dele e os consumidores que ele administra.

Quem cria serviço, chave e adoção é pessoa `SUPER_ADMIN` com MFA (a rota confere). A chave só diz quem é; o que ela alcança está em
`consumidores.servico_id`, e o que ela pode está na rota (`app.api.admin_operador.exigir_operador_ou_servico`).
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from datetime import UTC, datetime, timedelta
from typing import Final

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.security import PREFIXO_CHAVE_SERVICO, gerar_api_key, hash_api_key
from app.db.models.consumidor import CONSUMIDOR_PADRAO_ID, Consumidor
from app.db.models.servico import ChaveDeServico, Servico

#: A atual e a que a substitui, durante a troca.
CHAVES_EM_VIGOR: Final = 2


class ChaveRecusada(Exception):
    """`motivo` vai para a trilha e o log; a resposta é a mesma para todos. `chave`: a reconhecida, se houve uma."""

    def __init__(self, motivo: str, chave: ChaveDeServico | None = None) -> None:
        super().__init__(motivo)
        self.motivo = motivo
        self.chave = chave


class NaoEncontrado(Exception):
    """Serviço, chave dele ou consumidor que não existe."""


class NomeJaExiste(Exception):
    """Já há serviço com o nome."""


async def autenticar(sessao: AsyncSession, chave: str, *, travar: bool = False) -> ChaveDeServico:
    """A chave em vigor. `travar`: relida e só desta transação até o fim; quem a revoga espera por ela."""
    consulta = (
        select(ChaveDeServico)
        .where(ChaveDeServico.chave_hash == hash_api_key(chave))
        .execution_options(populate_existing=True)
    )
    if travar:
        consulta = consulta.with_for_update(key_share=True)
    achada = await sessao.scalar(consulta)
    if achada is None:
        raise ChaveRecusada("desconhecida")
    # Fora da sessão ela continua legível depois do rollback de um pedido recusado.
    sessao.expunge(achada)
    if achada.revogada_em is not None:
        raise ChaveRecusada("revogada", achada)
    if achada.expira_em is not None and achada.expira_em <= datetime.now(UTC):
        raise ChaveRecusada("vencida", achada)
    return achada


async def criar(
    sessao: AsyncSession, *, nome: str, dias_validade: int | None, ator: str
) -> tuple[Servico, ChaveDeServico, str]:
    """Serviço novo com a primeira chave. Em claro, só no retorno."""
    servico = Servico(nome=nome, criado_por=ator)
    try:
        async with sessao.begin_nested():
            sessao.add(servico)
            await sessao.flush()
    except IntegrityError as exc:
        raise NomeJaExiste(f"já existe serviço com o nome {nome!r}") from exc
    await auditoria.registrar(
        sessao,
        acao="servico.criar",
        recurso_tipo="servico",
        recurso_id=str(servico.id),
        ator=ator,
        resultado="criado",
    )
    chave, valor = await emitir_chave(sessao, servico.id, dias_validade=dias_validade, ator=ator)
    return servico, chave, valor


async def _travar(sessao: AsyncSession, servico_id: uuid.UUID) -> Servico:
    servico = await sessao.get(Servico, servico_id, with_for_update={"key_share": True})
    if servico is None:
        raise NaoEncontrado("serviço não encontrado")
    return servico


async def emitir_chave(
    sessao: AsyncSession, servico_id: uuid.UUID, *, dias_validade: int | None, ator: str
) -> tuple[ChaveDeServico, str]:
    """Outra chave do serviço, sem tocar na que existe. Com duas em vigor, `CHAVES_LIMITE`."""
    # Emissões simultâneas em fila: o teto não é furado.
    await _travar(sessao, servico_id)
    agora = datetime.now(UTC)
    em_vigor = await sessao.scalar(
        select(func.count())
        .select_from(ChaveDeServico)
        .where(
            ChaveDeServico.servico_id == servico_id,
            ChaveDeServico.revogada_em.is_(None),
            or_(ChaveDeServico.expira_em.is_(None), ChaveDeServico.expira_em > agora),
        )
    )
    if (em_vigor or 0) >= CHAVES_EM_VIGOR:
        raise ErroDeCliente(
            CodigoErro.CHAVES_LIMITE,
            detalhe=f"o serviço já tem {CHAVES_EM_VIGOR} chaves em vigor: revogue uma antes de emitir outra",
        )
    valor, prefixo, chave_hash = gerar_api_key(PREFIXO_CHAVE_SERVICO)
    chave = ChaveDeServico(
        servico_id=servico_id,
        prefixo=prefixo,
        chave_hash=chave_hash,
        criada_por=ator,
        expira_em=agora + timedelta(days=dias_validade) if dias_validade else None,
    )
    sessao.add(chave)
    await sessao.flush()
    await _chave_na_trilha(sessao, chave, acao="servico.chave.emitir", ator=ator)
    return chave, valor


async def revogar_chave(
    sessao: AsyncSession, servico_id: uuid.UUID, chave_id: uuid.UUID, *, ator: str
) -> ChaveDeServico:
    """Espera o pedido que já reconferiu a chave terminar; depois do commit, nenhum outro passa. Repetir não muda nada."""
    chave = await sessao.scalar(
        select(ChaveDeServico)
        .where(ChaveDeServico.id == chave_id, ChaveDeServico.servico_id == servico_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if chave is None:
        raise NaoEncontrado("chave de serviço não encontrada")
    if chave.revogada_em is None:
        chave.revogada_em = datetime.now(UTC)
        await sessao.flush()
        await _chave_na_trilha(sessao, chave, acao="servico.chave.revogar", ator=ator)
    return chave


async def _chave_na_trilha(
    sessao: AsyncSession, chave: ChaveDeServico, *, acao: str, ator: str
) -> None:
    await auditoria.registrar(
        sessao,
        acao=acao,
        recurso_tipo="chave_servico",
        recurso_id=str(chave.id),
        ator=ator,
        resultado="revogada" if chave.revogada_em else "emitida",
        detalhe={
            "servico": str(chave.servico_id),
            "prefixo_novo": chave.prefixo,
            "expira_em": chave.expira_em.isoformat() if chave.expira_em else "sem prazo",
        },
    )


async def listar(
    sessao: AsyncSession,
) -> list[tuple[Servico, Sequence[ChaveDeServico], int]]:
    """Cada serviço com as chaves dele e quantos consumidores administra."""
    servicos = (
        await sessao.scalars(select(Servico).order_by(Servico.created_at, Servico.id))
    ).all()
    chaves = (
        await sessao.scalars(
            select(ChaveDeServico).order_by(ChaveDeServico.created_at, ChaveDeServico.id)
        )
    ).all()
    totais = (
        await sessao.execute(
            select(Consumidor.servico_id, func.count())
            .where(Consumidor.servico_id.is_not(None))
            .group_by(Consumidor.servico_id)
        )
    ).all()
    quantos = {servico_id: total for servico_id, total in totais}
    return [
        (s, [c for c in chaves if c.servico_id == s.id], quantos.get(s.id, 0)) for s in servicos
    ]


def exigir_escopos(pedidos: Collection[str] | None, permitidos: Collection[str]) -> None:
    """O que a chave de serviço dá a credencial ou chave de empresa. Nulo é acesso sem restrição, e também fica de fora."""
    a_mais = sorted(set(pedidos or ()) - set(permitidos))
    if pedidos is None or a_mais:
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe="a chave de serviço só dá os escopos: " + ", ".join(permitidos),
            escopos_a_mais=a_mais,
        )


async def adotar(
    sessao: AsyncSession, servico_id: uuid.UUID, ids: Sequence[uuid.UUID], *, ator: str
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    """Passa os consumidores ao serviço, todos ou nenhum. Devolve os adotados agora e os que já eram dele.

    Há de outro serviço na lista: `CONSUMIDOR_NAO_ADOTAVEL`. O consumidor padrão também: é o dono de toda empresa anterior ao multiconsumidor.
    """
    servico = await _travar(sessao, servico_id)
    pedidos = sorted(set(ids))
    achados = (
        await sessao.scalars(
            select(Consumidor)
            .where(Consumidor.id.in_(pedidos))
            # A mesma ordem em toda adoção: duas listas cruzadas não se travam.
            .order_by(Consumidor.id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    ).all()
    if len(achados) != len(pedidos):
        raise NaoEncontrado("consumidor não encontrado")
    recusados = [
        str(c.id)
        for c in achados
        if c.id == CONSUMIDOR_PADRAO_ID or c.servico_id not in (None, servico.id)
    ]
    if recusados:
        raise ErroDeCliente(CodigoErro.CONSUMIDOR_NAO_ADOTAVEL, recusados=recusados)
    novos = [c for c in achados if c.servico_id is None]
    for consumidor in novos:
        consumidor.servico_id = servico.id
    adotados = [c.id for c in novos]
    if adotados:
        await _alcance_na_trilha(sessao, servico.id, adotados, resultado="adotados", ator=ator)
    return adotados, [c.id for c in achados if c.id not in adotados]


async def soltar(
    sessao: AsyncSession, servico_id: uuid.UUID, consumidor_id: uuid.UUID, *, ator: str
) -> None:
    """Tira o consumidor do alcance do serviço. Só a plataforma o administra a partir daí."""
    consumidor = await sessao.scalar(
        select(Consumidor)
        .where(Consumidor.id == consumidor_id, Consumidor.servico_id == servico_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if consumidor is None:
        raise NaoEncontrado("consumidor não encontrado")
    consumidor.servico_id = None
    await _alcance_na_trilha(sessao, servico_id, [consumidor.id], resultado="solto", ator=ator)


async def _alcance_na_trilha(
    sessao: AsyncSession,
    servico_id: uuid.UUID,
    ids: Sequence[uuid.UUID],
    *,
    resultado: str,
    ator: str,
) -> None:
    await auditoria.registrar(
        sessao,
        acao="servico.consumidores",
        recurso_tipo="servico",
        recurso_id=str(servico_id),
        ator=ator,
        resultado=resultado,
        detalhe={"consumidores": ",".join(map(str, ids))},
    )


__all__ = [
    "CHAVES_EM_VIGOR",
    "ChaveRecusada",
    "NaoEncontrado",
    "NomeJaExiste",
    "adotar",
    "autenticar",
    "criar",
    "emitir_chave",
    "exigir_escopos",
    "listar",
    "revogar_chave",
    "soltar",
]
