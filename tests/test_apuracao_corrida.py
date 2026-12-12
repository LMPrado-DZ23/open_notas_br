"""Regressão: consolidação concorrente da mesma competência não pode colidir na constraint.

Antes: duas sessões chamavam `service.consolidar` ao mesmo tempo, as duas faziam o `select` antes de
qualquer commit, não achavam a apuração e tentavam inserir — a segunda violava
`uq_tax_assessments_tenant_competencia_provedor`, e na rota isso virava 500.

Depois: `travar(db, tenant, "apuracao:<competência>:<provedor>")` serializa o par antes da consulta,
como a emissão faz com a Idempotency-Key. A segunda sessão espera o commit da primeira e atualiza.

O teste chama o serviço com duas sessões independentes porque o `ASGITransport` serializa as
requisições do teste no pool — a corrida não aparece por HTTP, mas aparece no banco.
"""

from __future__ import annotations

import asyncio

import pytest
from app.assessment import service
from app.db.models.enums import AmbienteFiscal
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError


@pytest.fixture
async def tenant_apuracao(cliente) -> dict:
    resposta = await cliente.post(
        "/v1/tenants", json={"slug": "corrida-servico", "nome": "Corrida Servico LTDA"}
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


async def test_consolidacao_concorrente_nao_colide(cliente, tenant_apuracao) -> None:
    from uuid import UUID

    tenant_id = UUID(tenant_apuracao["id"])
    fabrica = obter_sessionmaker()

    async def consolidar() -> str:
        async with fabrica() as sessao:
            tenant = await sessao.scalar(select(Tenant).where(Tenant.id == tenant_id))
            assert tenant is not None
            try:
                await service.consolidar(
                    sessao,
                    tenant.id,
                    "2026-11",
                    ambiente=AmbienteFiscal.HOMOLOGACAO,
                )
                await sessao.commit()
                return "ok"
            except IntegrityError:
                await sessao.rollback()
                return "IntegrityError"

    resultados = await asyncio.gather(
        consolidar(),
        consolidar(),
    )

    assert "IntegrityError" not in resultados, (
        f"duas consolidações simultâneas colidiram na constraint única: {resultados}"
    )
