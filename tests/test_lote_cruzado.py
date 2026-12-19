"""Reprodução: dois lotes diferentes com a mesma chave colidem na constraint de idempotência.

Dentro do mesmo lote, o `UPDATE batch_jobs` serializa os workers (adendo 31). Entre lotes diferentes
não há nada: cada `processar` faz o `select` de existência, não vê a fatura do outro e tenta inserir a
mesma `Idempotency-Key`. Sem trava, a segunda transação viola
`uq_invoices_tenant_idempotency_key` e a linha é reportada como **falhou** — mesmo que a nota da outra
linha exista.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from app.batches import service as lote_service
from app.batches.csv import ler_csv
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfse import servico as emissao_service
from sqlalchemy import func, select

CHAVE = "lote-cruzado-0001"
CSV = (
    b"idempotency_key,valor,descricao,data_competencia\n"
    + CHAVE.encode()
    + b",10.00,Servico compartilhado,2026-11-28\n"
)


@pytest.fixture
async def tenant_lote(sessao_db) -> Tenant:
    tenant = Tenant(
        slug=f"cruzado-{uuid.uuid4().hex[:8]}",
        nome="Cruzado LTDA",
        api_key_prefix="cruz",
        api_key_hash="4" * 16,
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


async def test_dois_lotes_com_a_mesma_chave(tenant_lote, monkeypatch) -> None:
    chamadas = {"n": 0}

    async def emitir_fake(sessao, tenant, invoice, **kwargs):
        chamadas["n"] += 1
        if chamadas["n"] == 1:
            # A mantém a transação aberta com a fatura já inserida: é a janela em que B
            # passa pelo `select` sem ver nada e tenta inserir a mesma chave.
            await asyncio.sleep(0.6)
        invoice.status = StatusFatura.AUTORIZADA
        invoice.protocolo = "135260000000001"
        invoice.chave = "1" * 44
        await sessao.flush()
        return SimpleNamespace(chave=invoice.chave)

    monkeypatch.setattr(emissao_service, "emitir", emitir_fake)

    fabrica = obter_sessionmaker()
    async with fabrica() as preparo:
        job_a, _ = await lote_service.criar(
            preparo, tenant_lote, nome_arquivo="a.csv", conteudo=CSV
        )
        job_b, _ = await lote_service.criar(
            preparo, tenant_lote, nome_arquivo="b.csv", conteudo=CSV
        )
        await preparo.commit()
        id_a, id_b = job_a.id, job_b.id

    async def processar(job_id) -> tuple[str, str]:
        async with fabrica() as sessao:
            job = await sessao.get(lote_service.BatchJob, job_id)
            dono = await sessao.get(Tenant, tenant_lote.id)
            assert job is not None and dono is not None
            processado = await lote_service.processar(sessao, job, ler_csv(CSV), dono, adapter=None)
            linha = (processado.relatorio or [{}])[0]
            await sessao.commit()
            return str(processado.status), str(linha.get("status"))

    tarefa_a = asyncio.create_task(processar(id_a))
    await asyncio.sleep(0.2)  # A já inseriu e ainda não commitou
    tarefa_b = asyncio.create_task(processar(id_b))
    await asyncio.sleep(0.1)

    _status_a, linha_a = await tarefa_a
    status_b, linha_b = await tarefa_b

    assert linha_a == "autorizado"
    assert linha_b in ("ja_existia", "autorizado"), (
        f"o lote B não reconheceu a fatura do lote A: linha={linha_b} status={status_b}"
    )

    async with fabrica() as conferencia:
        total = await conferencia.scalar(
            select(func.count())
            .select_from(Invoice)
            .where(Invoice.tenant_id == tenant_lote.id, Invoice.idempotency_key == CHAVE)
        )
    assert total == 1, f"existem {total} faturas para a mesma chave"
