"""Reprodução: o lote enfileirado (caminho padrão) não consegue emitir nenhuma linha.

`criar` grava em `job.relatorio` apenas `linha`, `status`, `erro` e `idempotency_key`. O worker
reidrata as linhas só com esses campos — sem `valor`, `descricao`, `competencia` nem tomador. Como
`LinhaLote.valida` só olha `erro`, a linha volta "válida" sem valor, e `_processar_linha` estoura no
`assert linha.valor is not None`.

Ou seja: `POST /v1/lotes` sem `processar_agora=true` — o default — não emite nada.
"""

from __future__ import annotations

import uuid

import pytest
from app.batches import service as lote_service
from app.db.models.tenant import Tenant
from app.nfse.adapter import SefinMockAdapter


@pytest.fixture
async def tenant_lote(cliente) -> dict:
    resposta = await cliente.post(
        "/v1/tenants", json={"slug": "lote-async", "nome": "Lote Async LTDA"}
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


CSV = (
    b"idempotency_key,valor,descricao,competencia\nlote-async-0001,10.00,Servico do lote,2026-11\n"
)


async def test_worker_consegue_processar_lote_enfileirado(cliente, tenant_lote, sessao_db) -> None:
    from tests.test_apuracao import preparar

    await preparar(cliente, tenant_lote)
    tenant = await sessao_db.get(Tenant, uuid.UUID(tenant_lote["id"]))
    assert tenant is not None

    job, _ = await lote_service.criar(sessao_db, tenant, nome_arquivo="lote.csv", conteudo=CSV)
    await sessao_db.commit()

    lote = lote_service.linhas_do_job(job)

    processado = await lote_service.processar(
        sessao_db, job, lote, tenant, adapter=SefinMockAdapter()
    )
    await sessao_db.commit()

    assert processado.sucesso == 1, (
        "o lote enfileirado não emitiu a linha: "
        f"relatório={processado.relatorio} status={processado.status}"
    )
