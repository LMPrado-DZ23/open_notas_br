"""Administração das chaves de serviço (`nbs_`): só pessoa `SUPER_ADMIN` com MFA recente (`exigir_super_admin`).

O que a chave de serviço abre está em cada rota que usa `exigir_operador_ou_servico`; nenhuma daqui.
"""

# B008: `Depends(...)` em default é o idioma do FastAPI.

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_operador import exigir_super_admin
from app.api.deps import resposta_com_segredo
from app.db.models.servico import ChaveDeServico
from app.db.session import get_session
from app.servicos import service
from app.servicos.schemas import (
    AdocaoIn,
    AdocaoOut,
    ChaveDeServicoEmitidaOut,
    ChaveDeServicoIn,
    ChaveDeServicoOut,
    ConsumidorSoltoOut,
    ServicoCriadoOut,
    ServicoIn,
    ServicoOut,
)

router = APIRouter(prefix="/admin/servicos", tags=["servicos"])


def _emitida(chave: ChaveDeServico, valor: str) -> ChaveDeServicoEmitidaOut:
    return ChaveDeServicoEmitidaOut(
        **ChaveDeServicoOut.model_validate(chave).model_dump(), chave=valor
    )


def _nao_encontrado(exc: service.NaoEncontrado) -> HTTPException:
    return HTTPException(status_code=404, detail=str(exc))


@router.post(
    "",
    response_model=ServicoCriadoOut,
    status_code=status.HTTP_201_CREATED,
    summary="Cria um serviço e a primeira chave dele (pessoa SUPER_ADMIN com MFA)",
    responses={409: {"description": "Já existe serviço com este nome"}},
    dependencies=[Depends(resposta_com_segredo)],
)
async def criar_servico(
    dados: ServicoIn,
    ator: str = Depends(exigir_super_admin),
    db: AsyncSession = Depends(get_session),
) -> ServicoCriadoOut:
    try:
        servico, chave, valor = await service.criar(
            db, nome=dados.nome, dias_validade=dados.dias_validade, ator=ator
        )
    except service.NomeJaExiste as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await db.commit()
    return ServicoCriadoOut(
        id=servico.id,
        nome=servico.nome,
        created_at=servico.created_at,
        chave=_emitida(chave, valor),
    )


@router.get(
    "",
    response_model=list[ServicoOut],
    summary="Serviços e chaves deles, sem segredo (pessoa SUPER_ADMIN com MFA)",
)
async def listar_servicos(
    _ator: str = Depends(exigir_super_admin), db: AsyncSession = Depends(get_session)
) -> list[ServicoOut]:
    return [
        ServicoOut(
            id=servico.id,
            nome=servico.nome,
            created_at=servico.created_at,
            consumidores=consumidores,
            chaves=[ChaveDeServicoOut.model_validate(c) for c in chaves],
        )
        for servico, chaves, consumidores in await service.listar(db)
    ]


@router.post(
    "/{servico_id}/chaves",
    response_model=ChaveDeServicoEmitidaOut,
    status_code=status.HTTP_201_CREATED,
    summary="Emite outra chave do serviço, sem tocar na que existe (pessoa SUPER_ADMIN com MFA)",
    description="As duas têm o mesmo alcance. Com duas em vigor, `409 CHAVES_LIMITE`: revogue uma antes.",
    dependencies=[Depends(resposta_com_segredo)],
)
async def emitir_chave_de_servico(
    servico_id: uuid.UUID,
    dados: ChaveDeServicoIn,
    ator: str = Depends(exigir_super_admin),
    db: AsyncSession = Depends(get_session),
) -> ChaveDeServicoEmitidaOut:
    try:
        chave, valor = await service.emitir_chave(
            db, servico_id, dias_validade=dados.dias_validade, ator=ator
        )
    except service.NaoEncontrado as exc:
        raise _nao_encontrado(exc) from exc
    await db.commit()
    return _emitida(chave, valor)


@router.delete(
    "/{servico_id}/chaves/{chave_id}",
    response_model=ChaveDeServicoOut,
    summary="Revoga uma chave do serviço na hora (pessoa SUPER_ADMIN com MFA)",
    description=(
        "O pedido em curso com ela termina antes ou recebe `401`. Consumidores, empresas e a outra chave do serviço não mudam. "
        "Repetir não muda nada."
    ),
)
async def revogar_chave_de_servico(
    servico_id: uuid.UUID,
    chave_id: uuid.UUID,
    ator: str = Depends(exigir_super_admin),
    db: AsyncSession = Depends(get_session),
) -> ChaveDeServicoOut:
    try:
        chave = await service.revogar_chave(db, servico_id, chave_id, ator=ator)
    except service.NaoEncontrado as exc:
        raise _nao_encontrado(exc) from exc
    await db.commit()
    return ChaveDeServicoOut.model_validate(chave)


@router.post(
    "/{servico_id}/consumidores",
    response_model=AdocaoOut,
    summary="Passa ao serviço consumidores que já existem (pessoa SUPER_ADMIN com MFA)",
    description=(
        "Todos ou nenhum. Id inexistente é `404`. Consumidor de outro serviço, ou o padrão do motor, é "
        "`409 CONSUMIDOR_NAO_ADOTAVEL`, com os ids em `recusados`."
    ),
)
async def adotar_consumidores(
    servico_id: uuid.UUID,
    dados: AdocaoIn,
    ator: str = Depends(exigir_super_admin),
    db: AsyncSession = Depends(get_session),
) -> AdocaoOut:
    try:
        adotados, ja_eram = await service.adotar(db, servico_id, dados.consumidor_ids, ator=ator)
    except service.NaoEncontrado as exc:
        raise _nao_encontrado(exc) from exc
    await db.commit()
    return AdocaoOut(servico_id=servico_id, adotados=adotados, ja_eram=ja_eram)


@router.delete(
    "/{servico_id}/consumidores/{consumidor_id}",
    response_model=ConsumidorSoltoOut,
    summary="Tira um consumidor do alcance do serviço (pessoa SUPER_ADMIN com MFA)",
)
async def soltar_consumidor(
    servico_id: uuid.UUID,
    consumidor_id: uuid.UUID,
    ator: str = Depends(exigir_super_admin),
    db: AsyncSession = Depends(get_session),
) -> ConsumidorSoltoOut:
    try:
        await service.soltar(db, servico_id, consumidor_id, ator=ator)
    except service.NaoEncontrado as exc:
        raise _nao_encontrado(exc) from exc
    await db.commit()
    return ConsumidorSoltoOut(servico_id=servico_id, consumidor_id=consumidor_id)
