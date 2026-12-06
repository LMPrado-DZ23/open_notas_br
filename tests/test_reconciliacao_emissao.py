"""D18 — reconciliação da emissão NFS-e travada em `PROCESSANDO`.

Decisão do dono: rota manual + varredor, com piso de 15 minutos.

O que se prova aqui: (1) o `id_dps` fica gravado no evento de timeout ambíguo; (2) a rota consulta
a DPS e conclui a fatura quando a nota existe; (3) segunda chamada devolve 409; (4) o varredor só
toca faturas acima do piso.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from app.core.config import Settings, get_settings
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice, InvoiceEvent
from app.nfse.adapter import RespostaEmissao, SefinMockAdapter
from app.nfse.errors import ErroSefin, TipoErroFiscal
from app.nfse.resiliencia import registro_padrao
from sqlalchemy import select, update

from tests.test_emissoes_ramos import (
    cabecalho,
    configurar,
    corpo_emissao,
    criar_tenant,
    enviar_certificado,
)

CHAVE = "chave-reconciliacao-0001"


def _resposta() -> RespostaEmissao:
    return RespostaEmissao(
        chave_acesso="35526000000000000000000000000000000000000000001",
        nfse_xml=b"<nfse/>",
        id_dps=None,
        codigo_status="100",
    )


async def _preparar(cliente, app_teste):
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    registro_padrao.resetar()
    tenant = await criar_tenant(cliente, "reconciliacao-nfse")
    await configurar(cliente, tenant)
    await enviar_certificado(cliente, tenant)
    return tenant


def _ambiguo(monkeypatch, *, acha_dps: bool, esperado: str | None = None) -> None:
    def emitir_ambiguo(self, dps_assinada):
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "conexão caiu depois do envio")

    def consultar_dps(self, id_dps):
        if not acha_dps:
            return None
        if esperado is not None:
            assert id_dps == esperado, "a reconciliação precisa consultar a DPS certa"
        return _resposta().chave_acesso

    def consultar_nfse(self, chave):
        return _resposta()

    monkeypatch.setattr(SefinMockAdapter, "emitir", emitir_ambiguo)
    monkeypatch.setattr(SefinMockAdapter, "consultar_dps", consultar_dps)
    monkeypatch.setattr(SefinMockAdapter, "consultar_nfse", consultar_nfse)


async def _travar_em_processando(cliente, tenant) -> str:
    resposta = await cliente.post(
        "/v1/emissoes", json=corpo_emissao(CHAVE), headers=cabecalho(tenant)
    )
    assert resposta.status_code == 502, resposta.text
    return resposta.json()["detail"] if isinstance(resposta.json(), dict) else ""


async def test_reconciliar_conclui_fatura_quando_a_nota_existe(
    cliente, app_teste, sessao_db, monkeypatch
) -> None:
    tenant = await _preparar(cliente, app_teste)
    _ambiguo(monkeypatch, acha_dps=False)
    await _travar_em_processando(cliente, tenant)

    invoice = await sessao_db.scalar(
        select(Invoice).where(Invoice.tenant_id == uuid.UUID(tenant["id"]))
    )
    assert invoice is not None
    assert invoice.status is StatusFatura.PROCESSANDO

    evento = await sessao_db.scalar(
        select(InvoiceEvent).where(
            InvoiceEvent.invoice_id == invoice.id, InvoiceEvent.tipo == "timeout_ambiguo"
        )
    )
    assert evento is not None
    assert (evento.requisicao or {}).get("id_dps"), "o evento não guardou o id_dps"

    esperado = (evento.requisicao or {})["id_dps"]
    _ambiguo(monkeypatch, acha_dps=True, esperado=esperado)
    resposta = await cliente.post(
        f"/v1/emissoes/{invoice.id}/reconciliar", headers=cabecalho(tenant)
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["status"] == StatusFatura.AUTORIZADA.value

    status_final = await sessao_db.scalar(select(Invoice.status).where(Invoice.id == invoice.id))
    assert status_final is StatusFatura.AUTORIZADA


async def test_reconciliar_de_novo_devolve_409(cliente, app_teste, sessao_db, monkeypatch) -> None:
    tenant = await _preparar(cliente, app_teste)
    _ambiguo(monkeypatch, acha_dps=False)
    await _travar_em_processando(cliente, tenant)
    invoice = await sessao_db.scalar(
        select(Invoice).where(Invoice.tenant_id == uuid.UUID(tenant["id"]))
    )
    assert invoice is not None

    _ambiguo(monkeypatch, acha_dps=True)
    primeira = await cliente.post(
        f"/v1/emissoes/{invoice.id}/reconciliar", headers=cabecalho(tenant)
    )
    assert primeira.status_code == 200, primeira.text

    segunda = await cliente.post(
        f"/v1/emissoes/{invoice.id}/reconciliar", headers=cabecalho(tenant)
    )
    assert segunda.status_code == 409, segunda.text


async def test_sem_id_dps_no_evento_recusa_409(cliente, app_teste, sessao_db, monkeypatch) -> None:
    tenant = await _preparar(cliente, app_teste)
    _ambiguo(monkeypatch, acha_dps=False)
    await _travar_em_processando(cliente, tenant)

    invoice = await sessao_db.scalar(
        select(Invoice).where(Invoice.tenant_id == uuid.UUID(tenant["id"]))
    )
    assert invoice is not None
    await sessao_db.execute(
        update(InvoiceEvent)
        .where(InvoiceEvent.invoice_id == invoice.id, InvoiceEvent.tipo == "timeout_ambiguo")
        .values(requisicao={})
    )
    await sessao_db.commit()

    resposta = await cliente.post(
        f"/v1/emissoes/{invoice.id}/reconciliar", headers=cabecalho(tenant)
    )
    assert resposta.status_code == 409, resposta.text
    assert "DPS" in resposta.text


async def test_varredor_respeita_o_piso_de_15_minutos(
    cliente, app_teste, sessao_db, monkeypatch
) -> None:
    from app.nfse import servico as emissao_service

    tenant = await _preparar(cliente, app_teste)
    tenant_id = uuid.UUID(tenant["id"])
    _ambiguo(monkeypatch, acha_dps=False)
    await _travar_em_processando(cliente, tenant)

    fatura = await sessao_db.scalar(select(Invoice).where(Invoice.tenant_id == tenant_id))
    assert fatura is not None

    # Recente: não deve ser tocada.
    recentes = await emissao_service.reconciliar_pendentes(
        sessao_db, adapter=SefinMockAdapter("2"), settings=get_settings()
    )
    assert fatura.id not in recentes

    # Envelhece a fatura para além do piso.
    await sessao_db.execute(
        update(Invoice)
        .where(Invoice.id == fatura.id)
        .values(updated_at=datetime.now(UTC) - timedelta(minutes=30))
    )
    await sessao_db.commit()

    _ambiguo(monkeypatch, acha_dps=True)
    concluidas = await emissao_service.reconciliar_pendentes(
        sessao_db, adapter=SefinMockAdapter("2"), settings=get_settings()
    )
    assert fatura.id in concluidas
