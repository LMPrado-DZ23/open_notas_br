"""Regressão: consulta DF-e concorrente não colide em `uq_dfe_documentos_tenant_nsu`.

Antes: `guardar` fazia `select` dos NSUs e inseria os que faltavam, sem trava. Duas consultas
simultâneas do mesmo intervalo não viam a linha uma da outra (READ COMMITTED) e tentavam inserir o
mesmo NSU — a segunda morria na unicidade, e na rota isso virava 500.

Depois: `travar(db, tenant_id, "dfe:consulta")` serializa o par antes da leitura. A segunda espera o
commit da primeira, vê o NSU gravado e conta como repetido.

A prova é determinística: A insere sem commitar; B tenta o mesmo NSU; A commita durante a espera.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.db.models.invoice import DfeDocumento
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfe import dfe_repositorio
from app.nfe.dfe import DocumentoDFe, ResultadoDistDFe
from sqlalchemy import func, select

from tests.test_fase2_certificado import CNPJ as CNPJ_DO_A1
from tests.trava_controlada import controlar_trava

NSU = "000000000000010"


def _resultado() -> ResultadoDistDFe:
    return ResultadoDistDFe(
        cstat="138",
        motivo=None,
        ultimo_nsu=NSU,
        max_nsu=NSU,
        documentos=(DocumentoDFe(nsu=NSU, schema="resNFe", xml=b"<resNFe/>"),),
        nsus=(NSU,),
    )


@pytest.fixture
async def tenant_dfe(sessao_db) -> Tenant:
    tenant = Tenant(
        slug=f"dfe-{uuid.uuid4().hex[:8]}",
        nome="DFe LTDA",
        api_key_prefix="dfe",
        api_key_hash="1" * 16,
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


async def test_consulta_dfe_concorrente_nao_estoura(tenant_dfe, sessao_db, monkeypatch) -> None:
    # Sem relógio: B espera a trava sem prazo, e A só commita depois de ver B esperando.
    trava = controlar_trava(monkeypatch)
    fabrica = obter_sessionmaker()

    async with fabrica() as a, fabrica() as b:
        resumo_a = await dfe_repositorio.guardar(
            a, tenant_id=tenant_dfe.id, cnpj=CNPJ_DO_A1, ambiente="2", resultado=_resultado()
        )
        assert resumo_a.novos == 1

        # B chega antes do commit de A. Sem a trava, ele inseriria o mesmo NSU e estouraria.
        tarefa_b = asyncio.create_task(
            dfe_repositorio.guardar(
                b, tenant_id=tenant_dfe.id, cnpj=CNPJ_DO_A1, ambiente="2", resultado=_resultado()
            )
        )
        await trava.ate_ficar_ocupada(tarefa_b)
        await a.commit()

        resumo_b = await tarefa_b
        await b.commit()

    assert resumo_b.novos == 0, "a segunda consulta inseriu de novo em vez de contar como repetido"
    assert resumo_b.repetidos == 1

    total = await sessao_db.scalar(
        select(func.count())
        .select_from(DfeDocumento)
        .where(DfeDocumento.tenant_id == tenant_dfe.id)
    )
    assert total == 1
