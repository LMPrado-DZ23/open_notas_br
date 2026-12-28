"""A referência que teve o registro apagado de `documentos_v2` não emite de novo, em nenhuma rota de emissão do `/v2`.

O gatilho da migration 0091 guarda a referência apagada. Sem a recusa, o mesmo pedido reenviado viraria uma segunda nota.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.db.models.contrato_v2 import DocumentoV2, ReferenciaV2Removida
from app.db.models.invoice import FiscalDocument
from app.db.session import obter_sessionmaker
from sqlalchemy import delete, func, select

from tests import contrato_v2_nfse_comum as nacional
from tests import dce_comum
from tests import nfe_conteudo_comum as nfe
from tests import test_aviso_total_dfe as total_dfe
from tests import test_nfse_municipal_v2 as municipal
from tests.contrato_v2_comum import cabecalho
from tests.nfe_comum import tenant_com_escopo
from tests.test_contrato_v2_nfse_conteudo import (
    dps_enviadas,
    emitir,
    normal,
    sefin,
    substituir,
    substituta,
    tenant,
)
from tests.test_dce_v2 import pedido as pedido_dce
from tests.test_integracoes import pronto
from tests.test_nfse_municipal_v2 import prestador, transporte

__all__ = ["normal", "prestador", "pronto", "sefin", "tenant", "transporte"]


async def _apagada(tenant: dict[str, Any], modelo: str, referencia: str) -> None:
    async with obter_sessionmaker()() as sessao:
        sessao.add(
            ReferenciaV2Removida(
                tenant_id=uuid.UUID(str(tenant["id"])), modelo=modelo, referencia=referencia
            )
        )
        await sessao.commit()


async def _total(modelo: type) -> int:
    async with obter_sessionmaker()() as sessao:
        return await sessao.scalar(select(func.count()).select_from(modelo)) or 0


def _recusada(resposta, referencia: str) -> None:
    corpo = resposta.json()
    assert (resposta.status_code, corpo["codigo"]) == (409, "IDEMPOTENCIA_CONFLITO"), resposta.text
    assert referencia in corpo["detail"] and "foi apagado" in corpo["detail"]
    assert corpo["pode_ter_sido_processada"] is True


@pytest.mark.parametrize(
    ("modelo", "cenario"), [("nfe", "venda_interna"), ("nfce", "nfce_pagamentos")]
)
async def test_nota_emitida_apagada_e_reenviada_nao_vira_a_segunda(
    cliente, tenant_pronto, modelo, cenario
) -> None:
    corpo = {**getattr(nfe, cenario)(), "referencia": uuid.uuid4().hex}
    rota = f"/v2/{modelo}/documentos"
    cab = cabecalho(tenant_pronto["cabecalho"], corpo)
    assert (await cliente.post(rota, json=corpo, headers=cab)).status_code == 201
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            delete(DocumentoV2).where(DocumentoV2.referencia == corpo["referencia"])
        )
        await sessao.commit()
    for _ in range(2):
        _recusada(await cliente.post(rota, json=corpo, headers=cab), corpo["referencia"])
    assert (await _total(FiscalDocument), await _total(DocumentoV2)) == (1, 0)


async def test_a_recusa_e_da_conta_do_modelo_e_da_referencia(cliente, tenant_pronto) -> None:
    corpo = {**nfe.venda_interna(), "referencia": uuid.uuid4().hex}
    outra = await tenant_com_escopo(cliente)
    await _apagada(outra["tenant"], "nfe", corpo["referencia"])
    await _apagada(tenant_pronto["tenant"], "nfce", corpo["referencia"])
    await _apagada(tenant_pronto["tenant"], "nfe", uuid.uuid4().hex)
    cab = cabecalho(tenant_pronto["cabecalho"], corpo)
    aceita = await cliente.post("/v2/nfe/documentos", json=corpo, headers=cab)
    assert aceita.status_code == 201, aceita.text


@pytest.mark.parametrize("modelo", total_dfe.MODELOS)
async def test_modelos_com_motor_proprio(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo
) -> None:
    referencia = uuid.uuid4().hex
    cab = await total_dfe._preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    dono = await cliente.get("/v1/me", headers=cab)
    await _apagada(dono.json(), modelo, referencia)
    corpo = {
        **total_dfe._pedido(modelo, total_dfe.PRIMEIRO),
        "referencia": referencia,
        "ambiente": "simulacao",
        "calculo": total_dfe.CALCULO,
    }
    resposta = await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers={**cab, "Idempotency-Key": referencia}
    )
    _recusada(resposta, referencia)
    assert await _total(FiscalDocument) == 0


async def test_dce(cliente, sessao_db, transporte_falso) -> None:
    tenant = await dce_comum.tenant_dce(cliente, sessao_db)
    corpo = pedido_dce()
    dono = await cliente.get("/v1/me", headers=tenant["cabecalho"])
    await _apagada(dono.json(), "dce", corpo["referencia"])
    cab = {**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]}
    _recusada(
        await cliente.post("/v2/dce/documentos", json=corpo, headers=cab), corpo["referencia"]
    )


async def test_nfse_nacional_na_emissao_e_na_substituicao(cliente, normal, sefin) -> None:
    original = nacional.corpo()
    assert (await emitir(cliente, normal, original)).status_code == 201
    apagada = nacional.corpo()
    await _apagada(normal, "nfse-nacional", apagada["referencia"])
    _recusada(await emitir(cliente, normal, apagada), apagada["referencia"])
    nova = substituta(referencia=apagada["referencia"])
    resposta = await substituir(cliente, normal, original["referencia"], nova)
    _recusada(resposta, nova["referencia"])
    assert len(dps_enviadas(sefin)) == 1


async def test_nfse_municipal_na_emissao_na_substituicao_e_no_lote(
    cliente, prestador, transporte
) -> None:
    antiga = (await municipal.autorizada(cliente, prestador))["referencia"]
    enviados = len(transporte.envios)
    avulsa = municipal.corpo()
    ref = avulsa["referencia"]
    await _apagada(prestador, "nfse-municipal", ref)
    _recusada(await municipal.emitir(cliente, prestador, avulsa), ref)
    troca = municipal.substituta(referencia=ref)
    rota = f"{municipal.BASE}/{antiga}/substituicao"
    _recusada(await municipal.emitir(cliente, prestador, troca, rota), ref)
    pedido = municipal.lote(municipal.corpo(), municipal.corpo(referencia=ref))
    resposta = await municipal.emitir(cliente, prestador, pedido, municipal.LOTES)
    assert (resposta.status_code, resposta.json()["codigo"]) == (409, "IDEMPOTENCIA_CONFLITO")
    assert ref in resposta.json()["detail"] and "foi apagado" in resposta.json()["detail"]
    assert len(transporte.envios) == enviados
