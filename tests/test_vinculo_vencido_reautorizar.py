"""Vínculo vencido não ocupa a vaga: o tenant autoriza de novo o mesmo consumidor sem revogar antes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.db.models.consumidor import VinculoConsumidor
from sqlalchemy import select, update

from tests.consumidor_comum import criar_consumidor, criar_tenant, ligar_admin, vincular


@pytest.fixture
async def cenario(cliente, app_teste):
    ligar_admin(app_teste)
    dono = await criar_consumidor(cliente, "dz23-barber")
    vinculado = await criar_consumidor(cliente, "brizu")
    outro = await criar_consumidor(cliente, "outro")
    tenant = await criar_tenant(cliente, dono, escopos=["leitura", "emissao"])
    yield tenant, vinculado, outro
    app_teste.dependency_overrides.clear()


async def _vencer(sessao, vinculo_id: str) -> None:
    await sessao.execute(
        update(VinculoConsumidor)
        .where(VinculoConsumidor.id == uuid.UUID(vinculo_id))
        .values(expira_em=datetime.now(UTC) - timedelta(seconds=1))
    )
    await sessao.commit()


async def test_reautoriza_o_vencido_e_a_credencial_antiga_nao_volta(
    cliente, sessao_db, cenario
) -> None:
    tenant, vinculado, outro = cenario
    antigo = await vincular(cliente, tenant, vinculado, ["leitura"])
    do_outro = await vincular(cliente, tenant, outro, ["leitura"])
    pedido = {"consumidor": vinculado["slug"], "escopos": ["leitura"]}
    vigente = await cliente.post("/v1/me/vinculos", json=pedido, headers=tenant["cab"])
    assert vigente.status_code == 409, "vínculo dentro do prazo continua sendo conflito"

    assert (await cliente.get("/v1/apuracoes", headers=do_outro["cab"])).status_code == 200
    await _vencer(sessao_db, antigo["id"])
    await _vencer(sessao_db, do_outro["id"])
    novo = await vincular(cliente, tenant, vinculado, ["leitura"])

    assert novo["id"] != antigo["id"]
    assert (await cliente.get("/v1/apuracoes", headers=novo["cab"])).status_code == 200
    assert (await cliente.get("/v1/apuracoes", headers=antigo["cab"])).status_code == 401
    linhas = (
        await sessao_db.execute(
            select(
                VinculoConsumidor.id, VinculoConsumidor.revogado_em, VinculoConsumidor.chave_hash
            )
        )
    ).all()
    por_id = {str(linha.id): linha for linha in linhas}
    assert por_id[antigo["id"]].revogado_em is not None
    assert por_id[antigo["id"]].chave_hash is None
    assert por_id[novo["id"]].revogado_em is None
    assert por_id[do_outro["id"]].revogado_em is None
