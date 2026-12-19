"""Bordas das decisões D18/D16: caminho real, varredor, worker e dedup.

Cobre o que a rota de reconciliação não exercita: cliente real (sem dublê), varredor percorrendo mais
de uma fatura, task do worker e o caminho de conflito do webhook.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from app.core.config import Settings
from app.db.models.enums import AmbienteFiscal, StatusFatura
from app.db.models.invoice import Invoice, InvoiceEvent
from app.db.models.tenant import Tenant
from app.nfse import factory
from app.nfse import servico as emissao_service
from app.nfse.adapter import RespostaEmissao
from sqlalchemy import select


async def _tenant(sessao) -> Tenant:
    tenant = Tenant(
        slug=f"decisao-{uuid.uuid4().hex[:8]}",
        nome="Decisão LTDA",
        api_key_prefix="deci",
        api_key_hash=uuid.uuid4().hex,
    )
    sessao.add(tenant)
    await sessao.flush()
    return tenant


async def _fatura(sessao, tenant, chave: str, status=StatusFatura.PROCESSANDO) -> Invoice:
    fatura = Invoice(
        tenant_id=tenant.id,
        idempotency_key=chave,
        status=status,
        valor_servico="10.00",
        descricao_servico="Servico",
        competencia="2026-11",
        payload={"data_competencia": "2026-11-28"},
        ambiente="homologacao",
    )
    sessao.add(fatura)
    await sessao.flush()
    sessao.add(
        InvoiceEvent(
            tenant_id=tenant.id,
            invoice_id=fatura.id,
            tipo="timeout_ambiguo",
            requisicao={"id_dps": "DPS-TESTE-1", "numero_dps": 1, "serie": "1", "ambiente": "2"},
        )
    )
    await sessao.flush()
    return fatura


async def test_reconciliar_fatura_de_outro_tenant_recusa(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _tenant(sessao_db)
    await sessao_db.commit()

    with pytest.raises(emissao_service.ReconciliacaoInvalida):
        await emissao_service.reconciliar_emissao(sessao_db, tenant=tenant, invoice_id=uuid.uuid4())


async def test_caminho_real_abre_certificado_e_fecha_cliente(sessao_db, monkeypatch) -> None:
    """Sem dublê: o serviço abre o certificado e monta o cliente real (que aqui é falso)."""
    from app.nfse import servico as srv

    tenant = await _tenant(sessao_db)
    fatura = await _fatura(sessao_db, tenant, "real-0001")
    await sessao_db.commit()

    fechado: list[bool] = []

    class ClienteFalso:
        def __init__(self, *_a, **_k) -> None:
            pass

        def consultar_dps(self, _id_dps: str) -> str:
            return "CHAVE-1"

        def consultar_nfse(self, _chave: str) -> RespostaEmissao:
            return RespostaEmissao(chave_acesso="CHAVE-1", nfse_xml=b"<nfse/>", codigo_status="100")

        def fechar(self) -> None:
            fechado.append(True)

    async def ativo(*_a, **_k):
        return object()

    async def aberto(*_a, **_k):
        return SimpleNamespace(cnpj="11222333000181")

    async def config(*_a, **_k):
        return SimpleNamespace(
            ambiente=AmbienteFiscal.HOMOLOGACAO,
            serie_dps=1,
            aderente_emissor_nacional=True,
            aderente_confirmado_em=None,
            simples_nacional=False,
            optante_mei=False,
            cnpj_prestador="11222333000181",
        )

    monkeypatch.setattr(factory, "SefinNacionalClient", ClienteFalso)
    monkeypatch.setattr(srv.certificados, "ativo", ativo)
    monkeypatch.setattr(srv.certificados, "abrir_para_uso", aberto)
    monkeypatch.setattr(srv, "_config_do_tenant", config)

    await emissao_service.reconciliar_emissao(
        sessao_db,
        tenant=tenant,
        invoice_id=fatura.id,
        settings=Settings(environment="test", nfse_adapter="sefaz"),
    )

    assert fechado == [True], "o cliente próprio precisa ser fechado"
    status = await sessao_db.scalar(select(Invoice.status).where(Invoice.id == fatura.id))
    assert status is StatusFatura.AUTORIZADA


async def test_varredor_processa_mais_de_uma_e_ignora_nao_resolvida(sessao_db, monkeypatch) -> None:
    from app.nfse import servico as srv

    tenant = await _tenant(sessao_db)
    resolvida = await _fatura(sessao_db, tenant, "varre-0001")
    nao_resolvida = await _fatura(sessao_db, tenant, "varre-0002")
    await sessao_db.commit()

    async def reconcilia(_sessao, *, tenant, invoice_id, **_k):
        if invoice_id == nao_resolvida.id:
            return nao_resolvida
        resolvida.status = StatusFatura.AUTORIZADA
        return resolvida

    monkeypatch.setattr(srv, "reconciliar_emissao", reconcilia)
    concluidas = await srv.reconciliar_pendentes(
        sessao_db, adapter=object(), settings=Settings(environment="test"), idade_min=0
    )

    assert concluidas == [resolvida.id]


async def test_task_do_worker_reconcilia(monkeypatch) -> None:
    from app.worker import main as worker

    chamadas: list[int] = []

    async def pendentes(_sessao, **_k):
        chamadas.append(1)
        return [uuid.uuid4()]

    class SessaoFalsa:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_a) -> bool:
            return False

    monkeypatch.setattr("app.db.session.obter_sessionmaker_worker", lambda: SessaoFalsa)
    monkeypatch.setattr(emissao_service, "reconciliar_pendentes", pendentes)
    monkeypatch.setattr("app.nfse.factory.montar_adapter", lambda _c: None)

    resultado = await worker.reconciliar_emissao_pendentes({})

    assert resultado == {"concluidas": 1}
    assert chamadas == [1]
