"""Isolamento por tenant nas rotas que recebem id de recurso.

O `test_contrato_tenant.py` guarda a **forma** do contrato (nenhum corpo/query aceita `tenant_id`).
Este guarda o **comportamento**: com id de recurso de outro tenant, a rota não pode devolver dado
alheio. A resposta correta é 404 — a existência do id não é informação que o outro cliente deva ver.

Cada caso usa recurso real criado no tenant A e tenta acessá-lo com a credencial do tenant B.
"""

from __future__ import annotations

import pytest

from tests.test_apuracao import COMPETENCIA, preparar
from tests.test_emissoes_ramos import cabecalho, corpo_emissao, criar_tenant, enviar_certificado


@pytest.fixture
async def dois_tenants(cliente, app_teste):
    from app.core.config import Settings, get_settings

    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    a = await criar_tenant(cliente, "isolamento-a")
    b = await criar_tenant(cliente, "isolamento-b")
    await preparar(cliente, a)
    # B também tem certificado: o 404 tem de vir do vínculo do recurso, não da falta de A1.
    await enviar_certificado(cliente, b)
    yield {"a": a, "b": b}
    app_teste.dependency_overrides.clear()


@pytest.fixture
async def emitida_em_a(cliente, dois_tenants):
    a = dois_tenants["a"]
    resposta = await cliente.post(
        "/v1/emissoes",
        json=corpo_emissao("isolamento-0001", data_competencia=f"{COMPETENCIA}-28"),
        headers=cabecalho(a),
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


async def _certificado_de(cliente, tenant) -> str:
    resposta = await cliente.get("/v1/me/certificados", headers=cabecalho(tenant))
    assert resposta.status_code == 200, resposta.text
    return resposta.json()[0]["id"]


async def test_detalhe_da_emissao_de_outro_tenant_da_404(
    cliente, dois_tenants, emitida_em_a
) -> None:
    resposta = await cliente.get(
        f"/v1/emissoes/{emitida_em_a['invoice_id']}", headers=cabecalho(dois_tenants["b"])
    )
    assert resposta.status_code == 404, resposta.text


async def test_danfse_de_outro_tenant_da_404(cliente, dois_tenants, emitida_em_a) -> None:
    resposta = await cliente.get(
        f"/v1/emissoes/{emitida_em_a['invoice_id']}/danfse",
        headers=cabecalho(dois_tenants["b"]),
    )
    assert resposta.status_code == 404, resposta.text


async def test_representacao_de_outro_tenant_da_404(cliente, dois_tenants, emitida_em_a) -> None:
    resposta = await cliente.get(
        f"/v1/emissoes/{emitida_em_a['invoice_id']}/representacao",
        headers=cabecalho(dois_tenants["b"]),
    )
    assert resposta.status_code == 404, resposta.text


async def test_cancelamento_de_outro_tenant_da_404(cliente, dois_tenants, emitida_em_a) -> None:
    resposta = await cliente.post(
        f"/v1/emissoes/{emitida_em_a['invoice_id']}/cancelamento",
        json={"c_motivo": "1", "x_motivo": "Cliente desistiu do servico antes da execucao"},
        headers=cabecalho(dois_tenants["b"]),
    )
    assert resposta.status_code == 404, resposta.text


async def test_apuracao_de_outro_tenant_da_404(cliente, dois_tenants, emitida_em_a) -> None:
    criada = await cliente.post(
        "/v1/apuracoes",
        json={"competencia": COMPETENCIA, "provedor": "man"},
        headers=cabecalho(dois_tenants["a"]),
    )
    assert criada.status_code == 200, criada.text
    apuracao_id = criada.json()["id"]

    b = cabecalho(dois_tenants["b"])
    assert (await cliente.get(f"/v1/apuracoes/{apuracao_id}", headers=b)).status_code == 404
    assert (await cliente.post(f"/v1/apuracoes/{apuracao_id}/guia", headers=b)).status_code == 404


async def test_usos_do_certificado_de_outro_tenant_da_404(cliente, dois_tenants) -> None:
    certificado_id = await _certificado_de(cliente, dois_tenants["a"])

    resposta = await cliente.get(
        f"/v1/me/certificados/{certificado_id}/usos",
        headers=cabecalho(dois_tenants["b"]),
    )
    assert resposta.status_code == 404, resposta.text


async def test_remover_certificado_de_outro_tenant_da_404(cliente, dois_tenants) -> None:
    certificado_id = await _certificado_de(cliente, dois_tenants["a"])

    resposta = await cliente.delete(
        f"/v1/me/certificados/{certificado_id}",
        headers=cabecalho(dois_tenants["b"]),
    )
    assert resposta.status_code == 404, resposta.text

    # E o certificado continua lá, no tenant dono.
    dono = await cliente.get("/v1/me/certificados", headers=cabecalho(dois_tenants["a"]))
    assert [c["id"] for c in dono.json()] == [certificado_id]


async def test_laudo_de_outro_tenant_nao_aparece(cliente, dois_tenants, emitida_em_a) -> None:
    resposta = await cliente.get(
        "/v1/tax/audit",
        params={"trace_id": emitida_em_a["invoice_id"]},
        headers=cabecalho(dois_tenants["b"]),
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["itens"] == [], "laudo de outro tenant vazou na consulta por trace_id"
