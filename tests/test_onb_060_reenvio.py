"""ONB-060: o aviso que o destino não aceita é reenviado com espera crescente por até 72 h e termina na fila morta."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import httpx
import pytest
from app.db.models.dlq import ItemDLQ
from app.db.models.enums import StatusWebhook
from app.db.models.ops import WebhookDelivery
from app.webhooks import service
from sqlalchemy import func, select

INICIO = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
DESTINO = "https://destino.invalid/hook"


@pytest.fixture
def relogio(monkeypatch):
    estado = {"agora": INICIO}
    monkeypatch.setattr(service, "_agora", lambda: estado["agora"])
    return estado


async def _aviso(cliente, tenant_pronto, sessao_db, url: str = DESTINO) -> WebhookDelivery:
    resposta = await cliente.post(
        "/v1/me/webhook", json={"url": DESTINO}, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    aviso = WebhookDelivery(
        tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
        tipo_evento="documento.estado_alterado",
        url_destino=url,
        payload={"modelo": "nfe"},
        status=StatusWebhook.PENDENTE,
        tentativas=0,
        proxima_tentativa=INICIO,
    )
    sessao_db.add(aviso)
    await sessao_db.commit()
    return aviso


@pytest.mark.parametrize("falha", [500, 503, 429, 408, None])
async def test_onb_060_reenvia_por_72_h_e_termina_na_fila_morta(
    falha, cliente, tenant_pronto, sessao_db, relogio
) -> None:
    aviso = await _aviso(cliente, tenant_pronto, sessao_db)
    assinaturas: list[str] = []

    def destino(pedido: httpx.Request) -> httpx.Response:
        assinaturas.append(pedido.headers["X-Notasbr-Delivery"])
        if falha is None:
            raise httpx.ConnectTimeout("sem resposta")
        return httpx.Response(falha)

    instantes = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(destino)) as http:
        while aviso.status is StatusWebhook.PENDENTE:
            relogio["agora"] = aviso.proxima_tentativa
            instantes.append(relogio["agora"])
            contagem = await service.processar_pendentes(sessao_db, cliente=http)
            assert sum(contagem.values()) == 1
            await sessao_db.refresh(aviso)
    esperas = [b - a for a, b in pairwise(instantes)]
    assert instantes[-1] - instantes[0] == timedelta(hours=72)
    assert esperas == sorted(esperas) and len(set(esperas)) == len(esperas)
    assert aviso.status is StatusWebhook.FALHOU and aviso.proxima_tentativa is None
    assert set(assinaturas) == {str(aviso.id)} and len(assinaturas) == len(instantes)
    itens = (await sessao_db.scalars(select(ItemDLQ))).all()
    assert [item.payload["entrega_id"] for item in itens] == [str(aviso.id)]


async def test_onb_060_destino_sem_resposta_nao_segura_a_fila_dos_outros(
    cliente, tenant_pronto, sessao_db, relogio
) -> None:
    for _ in range(3):
        await _aviso(cliente, tenant_pronto, sessao_db)
    vivo = await _aviso(cliente, tenant_pronto, sessao_db, "https://vivo.invalid/hook")
    chamadas: list[str] = []

    def destino(pedido: httpx.Request) -> httpx.Response:
        chamadas.append(pedido.url.host)
        if pedido.url.host == "destino.invalid":
            raise httpx.ReadTimeout("sem resposta")
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(destino)) as http:
        contagem = await service.processar_pendentes(sessao_db, cliente=http)
    await sessao_db.refresh(vivo)
    assert sorted(chamadas) == ["destino.invalid", "vivo.invalid"]
    assert contagem == {"entregues": 1, "pendentes": 1, "falhas": 0}
    assert vivo.status is StatusWebhook.ENTREGUE
    vencidos = await sessao_db.scalar(
        select(func.count()).where(
            WebhookDelivery.status == StatusWebhook.PENDENTE,
            WebhookDelivery.proxima_tentativa <= INICIO,
        )
    )
    assert vencidos == 2


async def test_onb_060_recusa_do_destino_nao_tira_os_outros_avisos_da_rodada(
    cliente, tenant_pronto, sessao_db, relogio
) -> None:
    for _ in range(2):
        await _aviso(cliente, tenant_pronto, sessao_db)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _pedido: httpx.Response(500))
    ) as http:
        contagem = await service.processar_pendentes(sessao_db, cliente=http)
    assert contagem == {"entregues": 0, "pendentes": 2, "falhas": 0}
