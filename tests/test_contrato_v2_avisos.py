"""ONB-060/072: avisos `certificado.vencendo` e `servico.degradado`, e reprocessamento de entrega pelo `/v2`.

O relógio é passado à tarefa (`agora`): nenhum teste depende da data real. A entrega HTTP usa um cliente
`httpx` com transporte em memória que só registra o que recebeu.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from app.core.resiliencia import registro_padrao
from app.db.models.enums import StatusWebhook
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import TenantCertificate
from app.webhooks import avisos
from app.webhooks import service as webhooks
from app.worker import main as worker
from sqlalchemy import select, update

from tests.contrato_v2_comum import cabecalho, pedido

AGORA = datetime(2027, 1, 10, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


async def _com_webhook(cliente, tenant) -> None:
    resposta = await cliente.post(
        "/v1/me/webhook",
        json={"url": "https://erp.example.com/webhook"},
        headers=tenant["cabecalho"],
    )
    assert resposta.status_code in (200, 201), resposta.text


async def _vencendo_em(sessao_db, tenant, dias: float) -> TenantCertificate:
    certificado = await sessao_db.scalar(
        select(TenantCertificate).where(
            TenantCertificate.tenant_id == uuid.UUID(tenant["tenant"]["id"])
        )
    )
    certificado.valido_ate = AGORA + timedelta(days=dias)
    await sessao_db.commit()
    return certificado


async def _avisos(sessao_db, tipo: str) -> list[WebhookDelivery]:
    sessao_db.expire_all()
    return list(
        (
            await sessao_db.scalars(
                select(WebhookDelivery)
                .where(WebhookDelivery.tipo_evento == tipo)
                .order_by(WebhookDelivery.created_at)
            )
        ).all()
    )


# ------------------------------------------------------------------ certificado.vencendo


@pytest.mark.parametrize(
    ("dias", "limiar"), [(45, None), (30, 30), (20, 30), (15, 15), (8, 15), (7, 7), (0.5, 1)]
)
def test_limiar_alcancado(dias, limiar):
    assert avisos.limiar_alcancado(dias) == limiar


async def test_certificado_vencendo_avisa_uma_vez_por_limiar(cliente, tenant_pronto, sessao_db):
    await _com_webhook(cliente, tenant_pronto)
    certificado_id = str((await _vencendo_em(sessao_db, tenant_pronto, 20)).id)

    assert await avisos.avisar_certificados_vencendo(sessao_db, agora=AGORA) == 1
    await sessao_db.commit()
    # A tarefa roda de novo no mesmo limiar: nada novo.
    await avisos.avisar_certificados_vencendo(sessao_db, agora=AGORA + timedelta(days=1))
    await sessao_db.commit()
    # Uma semana depois o certificado está a 6 dias: limiar 7.
    await avisos.avisar_certificados_vencendo(sessao_db, agora=AGORA + timedelta(days=14))
    await sessao_db.commit()

    enviados = await _avisos(sessao_db, "certificado.vencendo")
    assert [a.payload["limiar_dias"] for a in enviados] == [30, 7]
    assert [a.payload["sequencia_aviso"] for a in enviados] == [1, 3]
    assert set(enviados[0].payload) == {
        "chave",
        "certificado_id",
        "limiar_dias",
        "vence_em",
        "sequencia_aviso",
        "ocorrido_em",
    }
    assert enviados[0].payload["certificado_id"] == certificado_id
    # Corpo mínimo: nada do titular, do CNPJ ou do PFX.
    assert "cnpj" not in str(enviados[0].payload).lower()


async def test_certificado_longe_do_vencimento_nao_avisa(cliente, tenant_pronto, sessao_db):
    await _com_webhook(cliente, tenant_pronto)
    await _vencendo_em(sessao_db, tenant_pronto, 90)
    assert await avisos.avisar_certificados_vencendo(sessao_db, agora=AGORA) == 0


async def test_sem_webhook_configurado_nada_e_enfileirado(tenant_pronto, sessao_db):
    await _vencendo_em(sessao_db, tenant_pronto, 3)
    assert await avisos.avisar_certificados_vencendo(sessao_db, agora=AGORA) == 0


async def test_tarefa_do_worker_usa_o_relogio_do_contexto(
    cliente, tenant_pronto, sessao_db, monkeypatch
):
    """A tarefa periódica, como o ARQ a chama, sem relógio real."""
    from app.db.session import obter_sessionmaker

    await _com_webhook(cliente, tenant_pronto)
    await _vencendo_em(sessao_db, tenant_pronto, 14)
    monkeypatch.setattr("app.db.session.obter_sessionmaker_worker", obter_sessionmaker)

    assert await worker.avisar_certificados_vencendo({"agora": AGORA}) == {"enfileirados": 1}
    assert [a.payload["limiar_dias"] for a in await _avisos(sessao_db, "certificado.vencendo")] == [
        15
    ]
    nomes = {getattr(c.coroutine, "__name__", "") for c in worker.WorkerSettings.cron_jobs}
    assert "avisar_certificados_vencendo" in nomes


# ------------------------------------------------------------------ servico.degradado


async def test_circuito_que_abre_e_fecha_avisa_servico_degradado(
    cliente, tenant_pronto, sessao_db, monkeypatch
):
    relogio = [datetime.now(UTC)]

    class Relogio(datetime):
        @classmethod
        def now(cls, tz=None):
            return relogio[0]

    monkeypatch.setattr(avisos, "datetime", Relogio)
    await _com_webhook(cliente, tenant_pronto)
    circuito = registro_padrao.obter("simulador:autorizacao")
    for _ in range(circuito.limite_falhas - 1):
        circuito.registrar_falha()

    # A falha que faltava vem desta emissão: o circuito abre durante a chamada do tenant.
    sem_resposta = pedido(cenario_simulacao="sem_resposta")
    resposta = await cliente.post(
        "/v2/nfe/documentos",
        json=sem_resposta,
        headers=cabecalho(tenant_pronto["cabecalho"], sem_resposta),
    )
    assert resposta.status_code == 504
    degradado = await _avisos(sessao_db, "servico.degradado")
    assert [a.payload["estado"] for a in degradado] == ["degradado"]
    assert degradado[0].payload["servico"] == "simulador:autorizacao"

    # Passada a espera, a próxima emissão dá certo e o circuito fecha.
    circuito._aberto_em -= circuito.espera_s
    corpo = pedido()
    ok = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert ok.status_code == 201, ok.text
    # Uma mudança por janela: a volta dentro dela não é gravada.
    assert len(await _avisos(sessao_db, "servico.degradado")) == 1

    async def emitir() -> list[str]:
        outro = pedido()
        await cliente.post(
            "/v2/nfe/documentos", json=outro, headers=cabecalho(tenant_pronto["cabecalho"], outro)
        )
        return [a.payload["estado"] for a in await _avisos(sessao_db, "servico.degradado")]

    # Passada a janela, a chamada seguinte entrega a volta; a outra, com o circuito fechado, não repete.
    relogio[0] += avisos.JANELA_CIRCUITO
    assert await emitir() == ["degradado", "normalizado"]
    assert await emitir() == ["degradado", "normalizado"]


# ------------------------------------------------------------------ reprocessar entrega


async def _entrega_falha(cliente, tenant, sessao_db) -> WebhookDelivery:
    await _com_webhook(cliente, tenant)
    corpo = pedido()
    await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )
    entrega = (await _avisos(sessao_db, "documento.estado_alterado"))[0]
    await sessao_db.execute(
        update(WebhookDelivery)
        .where(WebhookDelivery.id == entrega.id)
        .values(status=StatusWebhook.FALHOU, tentativas=8, proxima_tentativa=None)
    )
    await sessao_db.commit()
    return entrega


async def test_reprocessar_entrega_falha_recoloca_a_mesma_entrega(
    cliente, tenant_pronto, sessao_db, monkeypatch
):
    async def dns_publico(host: str) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(webhooks, "_resolver_dns", dns_publico)
    entrega = await _entrega_falha(cliente, tenant_pronto, sessao_db)
    rota = f"/v2/webhooks/entregas/{entrega.id}/reprocessar"

    resposta = await cliente.post(rota, headers=tenant_pronto["cabecalho"])

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["status"] == "pending" and resposta.json()["reprocessada"] is True
    # Idempotente: pedir de novo não muda nada nem cria outra entrega.
    de_novo = await cliente.post(rota, headers=tenant_pronto["cabecalho"])
    assert de_novo.json()["reprocessada"] is False and de_novo.json()["status"] == "pending"
    total = len(await _avisos(sessao_db, "documento.estado_alterado"))
    assert total == 1

    # O worker entrega a mesma linha (mesmo X-Notasbr-Delivery), com o mesmo corpo.
    recebidos: list[httpx.Request] = []

    def receptor(requisicao: httpx.Request) -> httpx.Response:
        recebidos.append(requisicao)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(receptor)) as http:
        contagem = await webhooks.processar_pendentes(sessao_db, cliente=http)
    await sessao_db.commit()
    assert contagem["entregues"] == 1
    assert recebidos[0].headers["X-Notasbr-Delivery"] == str(entrega.id)
    assert b'"sequencia_aviso":1' in recebidos[0].content
    entregue = await cliente.post(rota, headers=tenant_pronto["cabecalho"])
    assert entregue.json()["status"] == "delivered" and entregue.json()["reprocessada"] is False


async def test_reprocessar_entrega_inexistente_e_404(cliente, tenant_pronto):
    resposta = await cliente.post(
        f"/v2/webhooks/entregas/{uuid.uuid4()}/reprocessar", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 404
    assert resposta.json()["codigo"] == "ENTREGA_NAO_ENCONTRADA"


async def test_job_repetido_no_mesmo_dia_nao_duplica_o_aviso(cliente, tenant_pronto, sessao_db):
    """Contraprova DeepSeek [MÉDIO]: o aviso leva a chave do fato e a repetição do job não cria outra entrega."""
    await _com_webhook(cliente, tenant_pronto)
    certificado_id = str((await _vencendo_em(sessao_db, tenant_pronto, 7)).id)
    for _ in range(3):
        await avisos.avisar_certificados_vencendo(sessao_db, agora=AGORA)
        await sessao_db.commit()

    enviados = await _avisos(sessao_db, "certificado.vencendo")
    assert len(enviados) == 1
    assert enviados[0].chave_evento == (
        f"certificado:{certificado_id}:7:certificado.vencendo:vencendo"
    )
