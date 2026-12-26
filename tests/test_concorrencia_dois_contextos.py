"""Concorrência da idempotência com dois contextos de banco independentes, e cota fail-closed.

O teste que já existia dispara duas requisições com `asyncio.gather` sobre **um** cliente ASGI. Aqui a
prova é outra: dois clientes HTTP independentes (sem serialização do cliente) e, no nível do banco, duas
sessões distintas tentando inserir a mesma `(tenant, idempotency_key)`. Se a constraint
`uq_invoices_tenant_idempotency_key` desaparecer, este teste falha mesmo que o serviço continue
"checando antes" — é a diferença entre lógica e garantia.
"""

from __future__ import annotations

import asyncio

import pytest
from app.core.config import Settings, get_settings
from app.db.models.invoice import Invoice
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.trava_controlada import em_andamento

CORPO = {
    "valor": "10.00",
    "descricao": "Servico de teste de concorrencia real",
    "competencia": "2026-11",
    "data_competencia": "2026-11-28",
    "municipio_ibge": "5200258",
}
CHAVE = "concorrente-dois-clientes-0001"


@pytest.fixture
async def pronto(cliente, app_teste):
    criado = await cliente.post(
        "/v1/tenants", json={"slug": "conc-dois", "nome": "Dois Clientes LTDA"}
    )
    tenant = criado.json()
    cabecalho = {"X-API-Key": tenant["api_key"]}

    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "municipio_ibge": "5200258",
            "regime_inicio": "2020-01-01",
            "uf": "GO",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010501",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
            "simples_nacional": False,
            "regime_tributario": 3,
        },
        headers=cabecalho,
    )
    await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cabecalho,
    )
    yield {"cabecalho": cabecalho, "tenant": tenant}
    app_teste.dependency_overrides.clear()


async def test_dois_clientes_independentes_criam_um_documento(app_teste, pronto, sessao_db) -> None:
    """Dois clientes HTTP separados, mesma Idempotency-Key: uma fatura só."""
    cabecalho = {**pronto["cabecalho"], "Idempotency-Key": CHAVE}

    async def enviar() -> tuple[int, str]:
        transporte = ASGITransport(app=app_teste)
        async with AsyncClient(transport=transporte, base_url="http://test") as http:
            resposta = await http.post("/v1/emissoes", json=CORPO, headers=cabecalho)
            # 409 retentável = a trava ficou ocupada até o prazo (depende da carga, não do código): o cliente
            # repete, como o contrato manda, e tem de receber o mesmo documento.
            while em_andamento(resposta):
                resposta = await http.post("/v1/emissoes", json=CORPO, headers=cabecalho)
            return resposta.status_code, resposta.json().get("invoice_id", "")

    (status_a, id_a), (status_b, id_b) = await asyncio.gather(enviar(), enviar())

    assert sorted([status_a, status_b]) == [200, 201], (status_a, status_b)
    assert id_a == id_b, "clientes independentes receberam documentos diferentes"

    total = (
        await sessao_db.execute(
            select(func.count()).select_from(Invoice).where(Invoice.idempotency_key == CHAVE)
        )
    ).scalar_one()
    assert total == 1


async def test_constraint_do_banco_recusa_insercao_duplicada(pronto, sessao_db) -> None:
    """Prova no banco: sem a constraint, a checagem do serviço seria só intenção.

    Insere a primeira linha numa sessão, e tenta a segunda em **outra sessão**. A exceção tem de vir do
    PostgreSQL (`IntegrityError`), não do Python.
    """
    from app.db.models.tenant import Tenant
    from app.db.session import obter_sessionmaker

    tenant_id = (
        await sessao_db.execute(select(Tenant.id).where(Tenant.slug == "conc-dois"))
    ).scalar_one()

    valores = {
        "tenant_id": tenant_id,
        "valor_servico": "10.00",
        "descricao_servico": "primeira",
        "competencia": "2026-11",
        "idempotency_key": "constraint-0001",
    }
    await sessao_db.execute(Invoice.__table__.insert().values(**valores))
    await sessao_db.commit()

    async with obter_sessionmaker()() as outra:
        with pytest.raises(IntegrityError):
            await outra.execute(Invoice.__table__.insert().values(**valores))
            await outra.commit()
