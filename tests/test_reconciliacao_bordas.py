"""Bordas da reconciliação (D18): 404, 422, sem DPS achada, erro da SEFIN e varredor.

Estes caminhos existem para o operador saber **por que** não reconciliou — e não podem ficar sem
teste, porque são justamente os que ninguém exercita no caminho feliz.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from app.core.config import Settings, get_settings
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice
from app.nfse.adapter import SefinMockAdapter
from app.nfse.errors import ErroSefin, TipoErroFiscal
from app.nfse.resiliencia import registro_padrao
from sqlalchemy import select

from tests.test_emissoes_ramos import (
    cabecalho,
    configurar,
    corpo_emissao,
    criar_tenant,
    enviar_certificado,
)

CHAVE = "chave-bordas-reconciliacao-01"


async def _preparar(cliente, app_teste, *_, sem_certificado: bool = False):
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    registro_padrao.resetar()
    tenant = await criar_tenant(cliente, "reconciliacao-bordas")
    await configurar(cliente, tenant)
    if not sem_certificado:
        await enviar_certificado(cliente, tenant)
    return tenant


def _ambiguo(monkeypatch, consultar_dps=None) -> None:
    def emitir_ambiguo(self, dps_assinada):
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "conexão caiu depois do envio")

    monkeypatch.setattr(SefinMockAdapter, "emitir", emitir_ambiguo)
    if consultar_dps is not None:
        monkeypatch.setattr(SefinMockAdapter, "consultar_dps", consultar_dps)


async def _travar(cliente, tenant) -> Invoice:
    resposta = await cliente.post(
        "/v1/emissoes", json=corpo_emissao(CHAVE), headers=cabecalho(tenant)
    )
    assert resposta.status_code == 502, resposta.text
    return resposta


async def test_reconciliar_fatura_inexistente_da_404(cliente, app_teste) -> None:
    tenant = await _preparar(cliente, app_teste)
    resposta = await cliente.post(
        f"/v1/emissoes/{uuid.uuid4()}/reconciliar", headers=cabecalho(tenant)
    )
    assert resposta.status_code == 404


async def test_reconciliar_sem_certificado_da_422(
    cliente, app_teste, sessao_db, monkeypatch
) -> None:
    tenant = await _preparar(cliente, app_teste)
    _ambiguo(monkeypatch)
    await _travar(cliente, tenant)

    invoice = await sessao_db.scalar(
        select(Invoice).where(Invoice.tenant_id == uuid.UUID(tenant["id"]))
    )
    assert invoice is not None

    # Caminho real (sem dublê) e certificado removido entre a emissão e a reconciliação.
    from app.db.models.tenant import TenantCertificate

    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="sefaz"
    )
    await sessao_db.execute(
        TenantCertificate.__table__.delete().where(
            TenantCertificate.tenant_id == uuid.UUID(tenant["id"])
        )
    )
    await sessao_db.commit()

    resposta = await cliente.post(
        f"/v1/emissoes/{invoice.id}/reconciliar", headers=cabecalho(tenant)
    )
    assert resposta.status_code == 422, (resposta.status_code, resposta.text)


async def test_dps_sem_nota_mantem_processando(cliente, app_teste, sessao_db, monkeypatch) -> None:
    tenant = await _preparar(cliente, app_teste)
    _ambiguo(monkeypatch)
    await _travar(cliente, tenant)

    invoice = await sessao_db.scalar(
        select(Invoice).where(Invoice.tenant_id == uuid.UUID(tenant["id"]))
    )
    assert invoice is not None

    _ambiguo(monkeypatch, consultar_dps=lambda self, id_dps: None)
    resposta = await cliente.post(
        f"/v1/emissoes/{invoice.id}/reconciliar", headers=cabecalho(tenant)
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["status"] == StatusFatura.PROCESSANDO.value


async def test_erro_da_sefin_na_consulta_nao_muda_estado(
    cliente, app_teste, sessao_db, monkeypatch
) -> None:
    tenant = await _preparar(cliente, app_teste)
    _ambiguo(monkeypatch)
    await _travar(cliente, tenant)

    invoice = await sessao_db.scalar(
        select(Invoice).where(Invoice.tenant_id == uuid.UUID(tenant["id"]))
    )
    assert invoice is not None

    def explode(self, id_dps):
        raise ErroSefin(TipoErroFiscal.INDISPONIVEL, "SEFIN fora do ar")

    _ambiguo(monkeypatch, consultar_dps=explode)
    resposta = await cliente.post(
        f"/v1/emissoes/{invoice.id}/reconciliar", headers=cabecalho(tenant)
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["status"] == StatusFatura.PROCESSANDO.value


async def test_varredor_ignora_fatura_de_outro_estado(sessao_db, monkeypatch) -> None:
    """O varredor consulta só PROCESSANDO: fatura autorizada não pode gerar consulta à toa."""
    from app.nfse import servico as servico_local

    chamadas: list[str] = []

    def consultar_dps(self, id_dps):
        chamadas.append(id_dps)
        return None

    monkeypatch.setattr(SefinMockAdapter, "consultar_dps", consultar_dps)

    tenant = await _tenant(sessao_db)
    fatura = Invoice(
        tenant_id=tenant.id,
        idempotency_key="varredor-borda-0001",
        status=StatusFatura.AUTORIZADA,
        valor_servico="10.00",
        descricao_servico="Servico",
        competencia="2026-11",
    )
    sessao_db.add(fatura)
    await sessao_db.commit()

    concluidas = await servico_local.reconciliar_pendentes(sessao_db, adapter=SefinMockAdapter("2"))
    assert concluidas == []
    assert chamadas == []


async def _tenant(sessao) -> SimpleNamespace:
    from app.db.models.tenant import Tenant

    tenant = Tenant(
        slug=f"borda-{uuid.uuid4().hex[:8]}",
        nome="Borda LTDA",
        api_key_prefix="bord",
        api_key_hash="b" * 16,
    )
    sessao.add(tenant)
    await sessao.flush()
    return tenant


async def test_varredor_nao_quebra_quando_reconciliacao_falha(sessao_db, monkeypatch) -> None:
    """Falha em uma fatura não pode parar a varredura das seguintes."""
    from app.core.config import get_settings as settings_local
    from app.nfse import servico as servico_local

    tenant = await _tenant(sessao_db)
    fatura = Invoice(
        tenant_id=tenant.id,
        idempotency_key="varredor-erro-0001",
        status=StatusFatura.PROCESSANDO,
        valor_servico="10.00",
        descricao_servico="Servico",
        competencia="2026-11",
        # Instante fixo no passado: com `now()` do banco, um relógio do container adiantado em relação
        # ao do processo deixava a fatura fora do corte e o teste passava sem varrer nada.
        updated_at=datetime(2000, 1, 1, tzinfo=UTC),
    )
    sessao_db.add(fatura)
    await sessao_db.commit()
    fatura_id = fatura.id
    tentadas: list[uuid.UUID] = []

    async def explode(*_a, invoice_id, **_k):
        tentadas.append(invoice_id)
        raise RuntimeError("falha simulada")

    monkeypatch.setattr(servico_local, "reconciliar_emissao", explode)
    concluidas = await servico_local.reconciliar_pendentes(
        sessao_db,
        adapter=SefinMockAdapter("2"),
        settings=settings_local(),
        idade_min=0,
    )
    assert concluidas == []
    assert fatura_id in tentadas
