"""O mês da contagem é o da emissão, mesmo quando a autorização chega meses depois, por consulta, varredor ou lote.

Cada caminho deixa a nota em dúvida pela rota de verdade; o pedido é então datado de novembro de 2025, e a autorização
acontece hoje. Em todos a nota conta em novembro. Já a recusada em novembro e **enviada de novo** é outra emissão, e
conta no mês do envio novo.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from app.core.config import get_settings
from app.core.fiscal import FUSO_BRASILIA
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.nfe import reconciliacao
from app.nfse import servico as emissao_service
from app.nfse.abrasf204.driver import ErroTransporteAbrasf
from app.nfse.abrasf204.transporte import TransporteAbrasfDoTenant
from app.nfse.adapter import SefinMockAdapter
from app.nfse.errors import ErroSefin, MensagemSefin, TipoErroFiscal
from app.tenants import uso_documentos
from sqlalchemy import select, update

from tests.apoio_emissao_municipal import (
    TransporteMunicipal,
    cabecalho,
    consulta_ok,
    emitir,
    enviar_lote,
    lote_processado,
)
from tests.apoio_origem import ORIGEM
from tests.test_nfce_consulta import (
    CHAVE_NFCE,
    CHAVE_NFE,
    TransporteResposta,
    _verificacao_proc_local,
    documento_nfce,
    documento_nfe,
    resposta_situacao,
)
from tests.test_reconciliacao_emissao import _ambiguo, _preparar, _travar_em_processando

pytest_plugins = ["tests.apoio_fixtures_municipal"]

NOVEMBRO = datetime(2025, 11, 10, 12, 0, tzinfo=UTC)


async def _datar_de_novembro(sessao, tenant_id: uuid.UUID) -> None:
    """O que já existe passa a ser de novembro: a fatura e, nos modelos com documento antes do envio, o documento."""
    await sessao.execute(
        update(Invoice).where(Invoice.tenant_id == tenant_id).values(created_at=NOVEMBRO)
    )
    await sessao.execute(
        update(FiscalDocument)
        .where(FiscalDocument.tenant_id == tenant_id)
        .values(created_at=NOVEMBRO, emitido_em=NOVEMBRO)
    )
    await sessao.commit()


async def _contagem(sessao, tenant_id: uuid.UUID) -> list[tuple[str, str, str, int]]:
    """Todos os meses, sem depender do mês em que o teste roda."""
    linhas = await uso_documentos.contar(
        sessao, [tenant_id], de=date(2020, 1, 1), ate=date(2099, 12, 1)
    )
    return [(linha.mes, linha.modelo, linha.estado, linha.total) for linha in linhas]


def _em_novembro(modelo: str, estado: str, total: int = 1) -> list[tuple[str, str, str, int]]:
    return [("2025-11", modelo, estado, total)]


async def _nacional_em_duvida(cliente, app_teste, sessao, monkeypatch) -> tuple[dict, Invoice]:
    tenant = await _preparar(cliente, app_teste)
    tenant_id = uuid.UUID(tenant["id"])
    _ambiguo(monkeypatch, acha_dps=False)
    await _travar_em_processando(cliente, tenant)
    await _datar_de_novembro(sessao, tenant_id)
    assert await _contagem(sessao, tenant_id) == _em_novembro("nfse", "em_duvida")
    _ambiguo(monkeypatch, acha_dps=True)
    fatura = await sessao.scalar(select(Invoice).where(Invoice.tenant_id == tenant_id))
    return tenant, fatura


async def test_nfse_nacional_pela_consulta(cliente, app_teste, sessao_db, monkeypatch) -> None:
    tenant, fatura = await _nacional_em_duvida(cliente, app_teste, sessao_db, monkeypatch)
    resposta = await cliente.post(
        f"/v1/emissoes/{fatura.id}/reconciliar",
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert resposta.json()["status"] == StatusFatura.AUTORIZADA.value, resposta.text
    assert await _contagem(sessao_db, uuid.UUID(tenant["id"])) == _em_novembro("nfse", "autorizada")


async def test_nfse_nacional_pelo_varredor(cliente, app_teste, sessao_db, monkeypatch) -> None:
    tenant, fatura = await _nacional_em_duvida(cliente, app_teste, sessao_db, monkeypatch)
    await sessao_db.execute(
        update(Invoice).values(updated_at=datetime.now(UTC) - timedelta(hours=1))
    )
    await sessao_db.commit()
    concluidas = await emissao_service.reconciliar_pendentes(
        sessao_db, adapter=SefinMockAdapter("2"), settings=get_settings()
    )
    assert concluidas == [fatura.id]
    assert await _contagem(sessao_db, uuid.UUID(tenant["id"])) == _em_novembro("nfse", "autorizada")


async def test_nfse_municipal_pela_consulta(cliente, sessao_db, prestador, transporte) -> None:
    tenant_id = uuid.UUID(prestador["id"])
    transporte.respostas["GerarNfse"] = [ErroTransporteAbrasf("timeout")]
    assert (await emitir(cliente, prestador, "atraso-0001")).status_code == 502
    await _datar_de_novembro(sessao_db, tenant_id)
    fatura_id = await sessao_db.scalar(select(Invoice.id))
    transporte.respostas["ConsultarNfsePorRps"] = [consulta_ok()]
    resposta = await cliente.post(
        f"/v1/emissoes/{fatura_id}/reconciliar", headers=cabecalho(prestador)
    )
    assert resposta.json()["status"] == StatusFatura.AUTORIZADA.value, resposta.text
    assert await _contagem(sessao_db, tenant_id) == _em_novembro("nfse", "autorizada")


async def test_nfse_municipal_pelo_varredor(
    cliente, sessao_db, prestador, transporte, monkeypatch
) -> None:
    tenant_id = uuid.UUID(prestador["id"])
    transporte.respostas["GerarNfse"] = [ErroTransporteAbrasf("timeout")]
    assert (await emitir(cliente, prestador, "atraso-0002")).status_code == 502
    await _datar_de_novembro(sessao_db, tenant_id)
    await sessao_db.execute(
        update(Invoice).values(updated_at=datetime.now(UTC) - timedelta(hours=1))
    )
    await sessao_db.commit()
    duble = TransporteMunicipal(ConsultarNfsePorRps=consulta_ok())
    monkeypatch.setattr(TransporteAbrasfDoTenant, "enviar", lambda self, **kw: duble.enviar(**kw))
    assert len(await emissao_service.reconciliar_pendentes(sessao_db)) == 1
    assert await _contagem(sessao_db, tenant_id) == _em_novembro("nfse", "autorizada")


async def test_nfse_municipal_pelo_lote_assincrono(
    cliente, sessao_db, prestador, transporte
) -> None:
    tenant_id = uuid.UUID(prestador["id"])
    lote_id = (await enviar_lote(cliente, prestador, "lote-atraso-aaaa")).json()["id"]
    await _datar_de_novembro(sessao_db, tenant_id)
    transporte.respostas["ConsultarLoteRps"] = [lote_processado(1, 2)]
    final = await cliente.post(
        f"/v1/nfse/lotes-rps/{lote_id}/consultar", headers=cabecalho(prestador)
    )
    assert final.json()["status"] == "processado", final.text
    assert await _contagem(sessao_db, tenant_id) == _em_novembro("nfse", "autorizada", 2)


async def test_nfe_e_nfce_pela_consulta(sessao_db, tenant_id, monkeypatch) -> None:
    """A consulta é o caminho das rotas, da reconsulta do `/v2` e do varredor de contingência."""
    monkeypatch.setattr(reconciliacao, "verificar_nfeproc", _verificacao_proc_local)
    await documento_nfce(sessao_db, tenant_id)
    await documento_nfe(sessao_db, tenant_id)
    await _datar_de_novembro(sessao_db, tenant_id)
    for chave, modelo in ((CHAVE_NFCE, "65"), (CHAVE_NFE, "55")):
        resultado = await reconciliacao.reconciliar(
            sessao_db,
            tenant_id=tenant_id,
            chave=chave,
            transporte=TransporteResposta(resposta_situacao(cstat="100", chave=chave)),
            url="https://homologacao.sefaz.invalida/consulta",
            modelo_esperado=modelo,
            ambiente="2",
            origem=ORIGEM,
        )
        assert resultado.autorizada is True
    assert await _contagem(sessao_db, tenant_id) == [
        ("2025-11", "nfce", "autorizada", 1),
        ("2025-11", "nfe", "autorizada", 1),
    ]


async def test_post_repetido_da_recusada_traz_a_data(
    cliente, app_teste, sessao_db, monkeypatch
) -> None:
    tenant = await _preparar(cliente, app_teste)

    def recusar(self, dps_assinada):
        raise ErroSefin(TipoErroFiscal.REJEICAO, "a SEFIN recusou", [MensagemSefin("E1", "x")])

    monkeypatch.setattr(SefinMockAdapter, "emitir", recusar)
    pedido = {"idempotency_key": "recusa-repetida-0001", "valor": "10.00", "descricao": "Servico"}
    chave = {"X-API-Key": tenant["api_key"]}
    primeira = await cliente.post("/v1/emissoes", json=pedido, headers=chave)
    assert primeira.status_code == 502, primeira.text
    repetida = await cliente.post("/v1/emissoes", json=pedido, headers=chave)
    assert (repetida.status_code, repetida.json()["status"]) == (200, "rejected"), repetida.text
    uma = await cliente.get(f"/v1/emissoes/{repetida.json()['invoice_id']}", headers=chave)
    assert repetida.json()["recusada_em"] == uma.json()["recusada_em"] is not None


@pytest.mark.parametrize(("aceita", "estado"), [(True, "autorizada"), (False, "rejeitada")])
async def test_recusada_enviada_de_novo_conta_no_mes_do_envio_novo(
    cliente, app_teste, sessao_db, monkeypatch, aceita, estado
) -> None:
    tenant = await _preparar(cliente, app_teste)
    tenant_id = uuid.UUID(tenant["id"])
    chave = {"X-API-Key": tenant["api_key"]}
    venda = {"evento_id": "venda-recusada-1", "valor": 10, "descricao": "Servico"}

    def recusar(self, dps_assinada):
        raise ErroSefin(TipoErroFiscal.REJEICAO, "a SEFIN recusou", [MensagemSefin("E1", "x")])

    with monkeypatch.context() as recusa:
        recusa.setattr(SefinMockAdapter, "emitir", recusar)
        primeira = await cliente.post("/v1/integracoes/dz23/vendas", json=venda, headers=chave)
    assert primeira.status_code == 422, primeira.text
    # A primeira tentativa inteira passa a ser de novembro.
    await _datar_de_novembro(sessao_db, tenant_id)
    await sessao_db.execute(
        update(InvoiceEvent).where(InvoiceEvent.tenant_id == tenant_id).values(created_at=NOVEMBRO)
    )
    await sessao_db.commit()
    assert await _contagem(sessao_db, tenant_id) == _em_novembro("nfse", "rejeitada")

    if not aceita:
        monkeypatch.setattr(SefinMockAdapter, "emitir", recusar)
    antes = f"{datetime.now(FUSO_BRASILIA):%Y-%m}"
    segunda = await cliente.post("/v1/integracoes/dz23/vendas", json=venda, headers=chave)
    depois = f"{datetime.now(FUSO_BRASILIA):%Y-%m}"
    assert segunda.status_code == (201 if aceita else 422), segunda.text
    sessao_db.expire_all()
    [(mes, modelo, situacao, total)] = await _contagem(sessao_db, tenant_id)
    assert mes in (antes, depois)
    assert (modelo, situacao, total) == ("nfse", estado, 1)
