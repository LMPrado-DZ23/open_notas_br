"""Reprodução: uma linha com erro derruba as anteriores do lote (rollback da transação inteira).

`_processar_linha` captura qualquer exceção e faz `await sessao.rollback()`. O lote processa várias
linhas na **mesma transação** (flush por linha, commit só no fim). Então a falha da linha 2 desfaz o
insert da linha 1 — mas o relatório continua dizendo "autorizado" para ela. O lote termina com
relatório que não corresponde ao banco.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from app.batches import service as lote_service
from app.batches.csv import ler_csv
from app.db.models.invoice import Invoice
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfse import servico as emissao_service
from sqlalchemy import func, select

CSV = (
    b"idempotency_key,valor,descricao,data_competencia\n"
    b"lote-parcial-0001,10.00,Servico ok,2026-11-28\n"
    b"lote-parcial-0002,20.00,Servico com erro,2026-11-28\n"
)


@pytest.fixture
async def tenant_lote(sessao_db) -> Tenant:
    tenant = Tenant(
        slug=f"lote-{uuid.uuid4().hex[:8]}",
        nome="Lote LTDA",
        api_key_prefix="lote",
        api_key_hash="3" * 16,
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


async def test_linha_com_erro_nao_derruba_as_anteriores(tenant_lote, monkeypatch) -> None:
    async def emitir_fake(sessao, tenant, invoice, **kwargs):
        if invoice.idempotency_key.endswith("0002"):
            raise RuntimeError("falha simulada na segunda linha")
        return SimpleNamespace(chave="1" * 44)

    monkeypatch.setattr(emissao_service, "emitir", emitir_fake)

    fabrica = obter_sessionmaker()
    async with fabrica() as sessao:
        job, _ = await lote_service.criar(
            sessao, tenant_lote, nome_arquivo="parcial.csv", conteudo=CSV
        )
        await sessao.commit()

        job = await sessao.get(lote_service.BatchJob, job.id)
        assert job is not None
        processado = await lote_service.processar(
            sessao, job, ler_csv(CSV), tenant_lote, adapter=None
        )
        job_id = processado.id
        await sessao.commit()

    async with fabrica() as leitura:
        job_lido = await leitura.get(lote_service.BatchJob, job_id)
        assert job_lido is not None
        relatorio = {item["idempotency_key"]: item["status"] for item in job_lido.relatorio or []}
    assert relatorio["lote-parcial-0001"] == "autorizado"
    assert relatorio["lote-parcial-0002"] == "falhou"

    async with fabrica() as conferencia:
        total = await conferencia.scalar(
            select(func.count())
            .select_from(Invoice)
            .where(
                Invoice.tenant_id == tenant_lote.id,
                Invoice.idempotency_key == "lote-parcial-0001",
            )
        )

    assert total == 1, (
        "a linha 1 foi reportada como autorizada mas a fatura não está no banco: "
        "o rollback da linha 2 desfez a linha 1"
    )
