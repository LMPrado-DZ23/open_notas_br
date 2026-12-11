"""A injeção do transporte do tenant não muda a ordem das recusas da emissão.

Este módulo usa só o que já existia antes do lote de mTLS (nenhum import do transporte novo): ele roda igual
contra a `main` anterior ao lote e contra a branch, e é essa a comparação. Em todos os casos o tenant **não**
tem certificado e a dependência de transporte **não** é substituída por dublê: se a dependência abrisse o
cofre ao ser resolvida, a resposta passaria a ser `CERTIFICADO_AUSENTE` em vez da recusa original.
"""

from __future__ import annotations

import uuid

from app.api.v1 import nfe_emissao
from app.core import idempotencia
from app.core.cota_emissao import CotaDeEmissaoExcedida
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

from tests.nfe_comum import tenant_com_escopo
from tests.test_nfe_emissao_servico import PEDIDO


async def _endpoint(sessao_db) -> None:
    sessao_db.add(
        WebserviceSefaz(
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.NFE_AUTORIZACAO,
            url="https://homologacao.sefaz.invalida/nfe/ws",
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao_db.commit()


async def test_cota_estourada_vem_antes_do_certificado(cliente, app_teste, sessao_db) -> None:
    class CotaEstourada:
        async def verificar(self, _tenant: str) -> None:
            raise CotaDeEmissaoExcedida(retry_after_s=7)

    dados = await tenant_com_escopo(cliente)
    await _endpoint(sessao_db)
    app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: CotaEstourada()
    try:
        resposta = await cliente.post(
            "/v1/nfe/emitir",
            json=PEDIDO,
            headers={**dados["cabecalho"], "Idempotency-Key": "ordem-cota-0001"},
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_cota, None)

    assert resposta.status_code == 429, resposta.text
    assert resposta.json()["codigo"] == "COTA_EXCEDIDA"


async def test_idempotencia_em_andamento_vem_antes_do_certificado(
    cliente, sessao_db, monkeypatch
) -> None:
    from app.db.session import obter_sessionmaker

    dados = await tenant_com_escopo(cliente)
    await _endpoint(sessao_db)
    monkeypatch.setattr(idempotencia, "ESPERA_MAXIMA_S", 0.3)
    chave = "ordem-trava-0001"
    async with obter_sessionmaker()() as outra:
        # Outra requisição com a mesma chave segura a trava (transação aberta).
        await idempotencia.travar(outra, uuid.UUID(dados["tenant"]["id"]), chave)
        resposta = await cliente.post(
            "/v1/nfe/emitir",
            json=PEDIDO,
            headers={**dados["cabecalho"], "Idempotency-Key": chave},
        )
        await outra.rollback()

    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"


async def test_pedido_invalido_vem_antes_do_certificado(cliente, sessao_db) -> None:
    dados = await tenant_com_escopo(cliente)
    await _endpoint(sessao_db)
    sem_emitente = {chave: valor for chave, valor in PEDIDO.items() if chave != "emitente"}

    resposta = await cliente.post(
        "/v1/nfe/emitir",
        json=sem_emitente,
        headers={**dados["cabecalho"], "Idempotency-Key": "ordem-pedido-0001"},
    )

    assert resposta.status_code == 422, resposta.text
    assert resposta.json().get("codigo") != "CERTIFICADO_AUSENTE"
    assert "errors" in resposta.json()


async def test_escopo_legado_vem_antes_do_certificado(cliente, sessao_db) -> None:
    criado = await cliente.post(
        "/v1/tenants", json={"slug": f"ordem-{uuid.uuid4().hex[:8]}", "nome": "Legado"}
    )
    await _endpoint(sessao_db)

    resposta = await cliente.post(
        "/v1/nfe/emitir",
        json=PEDIDO,
        headers={"X-API-Key": criado.json()["api_key"], "Idempotency-Key": "ordem-escopo-01"},
    )

    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"


async def test_sem_certificado_a_recusa_e_a_da_rota(cliente, sessao_db) -> None:
    """Passadas as recusas anteriores, falta de A1 continua `CERTIFICADO_AUSENTE`, da própria rota."""
    dados = await tenant_com_escopo(cliente)
    await _endpoint(sessao_db)

    resposta = await cliente.post(
        "/v1/nfe/emitir",
        json=PEDIDO,
        headers={**dados["cabecalho"], "Idempotency-Key": "ordem-cert-0001"},
    )

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"
