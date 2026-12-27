"""Reentrega pedida por uma pessoa: o aviso esgotado volta a sair, e quem prova é o destino que o recebe.

Os caminhos são três: `POST /v2/webhooks/entregas/{id}/reprocessar` (o tenant) e `POST /v1/admin/dlq/{id}/replay` nas duas
filas de webhook (a plataforma). O consumidor só lê as entregas dele (ADR 0015).
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from app.db.models.dlq import ItemDLQ, StatusDLQ
from app.db.models.enums import StatusWebhook
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.webhooks import service as webhook_service
from app.webhooks.service import MAX_TENTATIVAS
from app.worker import dlq as dlq_service
from sqlalchemy import select, update

from tests.consumidor_comum import (
    CAB_ADMIN,
    criar_consumidor,
    criar_tenant,
    ligar_admin,
    vincular,
)
from tests.test_webhook_prazo_e_vagas import _ler, _rodada

URL_TENANT = "https://dono.exemplo.com/hook"
URL_VINCULADO = "https://vinculado.exemplo.com/hook"


@pytest.fixture
async def cenario(cliente, app_teste, sessao_db):
    """Um aviso do vinculado, que também é aviso do tenant: duas entregas pendentes, uma para cada destino."""
    ligar_admin(app_teste)
    dono = await criar_consumidor(cliente, "dono")
    vinculado = await criar_consumidor(cliente, "vinculado")
    tenant = await criar_tenant(cliente, dono, escopos=["leitura", "emissao"])
    vinculo = await vincular(cliente, tenant, vinculado, ["leitura"])
    for rota, url, cab in (
        ("/v1/me/webhook", URL_TENANT, tenant["cab"]),
        ("/v1/consumidor/webhook", URL_VINCULADO, vinculado["cab"]),
    ):
        configurado = await cliente.post(rota, json={"url": url}, headers=cab)
        assert configurado.status_code == 200, configurado.text
    registro = await sessao_db.get(Tenant, uuid.UUID(tenant["id"]))
    await webhook_service.enfileirar(
        sessao_db,
        registro,
        tipo_evento="nfse.autorizada",
        payload={"invoice_id": "n1"},
        consumidor_origem=uuid.UUID(vinculado["id"]),
    )
    await sessao_db.commit()
    entregas = {e.url_destino: e.id for e in await sessao_db.scalars(select(WebhookDelivery))}
    assert set(entregas) == {URL_TENANT, URL_VINCULADO}
    yield {"tenant": tenant, "vinculado": vinculado, "vinculo": vinculo, "entregas": entregas}
    app_teste.dependency_overrides.clear()


async def _rodar(status: int) -> list[tuple[str, str]]:
    """Uma rodada do worker. Devolve o que chegou de verdade: destino e id da entrega."""
    chegou: list[tuple[str, str]] = []

    async def destino(pedido: httpx.Request) -> httpx.Response:
        chegou.append((str(pedido.url), pedido.headers["X-Notasbr-Delivery"]))
        return httpx.Response(status)

    await _rodada(destino)
    return sorted(chegou)


async def _esgotar(sessao_db) -> None:
    """Todas as entregas na última tentativa, e o destino fora do ar."""
    await sessao_db.execute(update(WebhookDelivery).values(tentativas=MAX_TENTATIVAS - 1))
    await sessao_db.commit()
    assert len(await _rodar(500)) == 2


async def _item(sessao_db, entrega_id: uuid.UUID, status: StatusDLQ = StatusDLQ.PENDENTE) -> Any:
    itens = (
        await sessao_db.execute(
            select(ItemDLQ.id, ItemDLQ.payload).where(
                ItemDLQ.fila == webhook_service.FILA_DLQ, ItemDLQ.status == status
            )
        )
    ).all()
    [item] = [i.id for i in itens if i.payload["entrega_id"] == str(entrega_id)]
    return item


async def _replay(cliente, cenario, item: uuid.UUID) -> httpx.Response:
    resposta: httpx.Response = await cliente.post(
        f"/v1/admin/dlq/{item}/replay",
        params={"tenant_id": cenario["tenant"]["id"]},
        headers=CAB_ADMIN,
    )
    return resposta


class TestPeloTenant:
    async def _reprocessar(self, cliente, cenario) -> dict[str, Any]:
        resposta = await cliente.post(
            f"/v2/webhooks/entregas/{cenario['entregas'][URL_TENANT]}/reprocessar",
            headers=cenario["tenant"]["cab"],
        )
        assert resposta.status_code == 200, resposta.text
        corpo: dict[str, Any] = resposta.json()
        return corpo

    async def test_aviso_esgotado_sai_de_novo_com_o_mesmo_id(
        self, cliente, sessao_db, cenario
    ) -> None:
        await _esgotar(sessao_db)
        aviso = cenario["entregas"][URL_TENANT]

        corpo = await self._reprocessar(cliente, cenario)

        assert corpo["reprocessada"] is True
        assert (corpo["status"], corpo["tentativas"]) == ("pending", 0)
        assert await _rodar(204) == [(URL_TENANT, str(aviso))]
        entrega = await _ler(aviso)
        assert (entrega.status, entrega.tentativas) == (StatusWebhook.ENTREGUE, 1)

    async def test_abre_outra_janela_de_tentativas_e_um_so_item_na_fila_morta(
        self, cliente, sessao_db, cenario
    ) -> None:
        await _esgotar(sessao_db)
        await self._reprocessar(cliente, cenario)

        assert len(await _rodar(500)) == 1

        aviso = cenario["entregas"][URL_TENANT]
        entrega = await _ler(aviso)
        assert (entrega.status, entrega.tentativas) == (StatusWebhook.PENDENTE, 1)
        await sessao_db.execute(
            update(WebhookDelivery)
            .where(WebhookDelivery.id == aviso)
            .values(tentativas=MAX_TENTATIVAS - 1, proxima_tentativa=webhook_service._agora())
        )
        await sessao_db.commit()
        assert len(await _rodar(500)) == 1
        assert await _item(sessao_db, aviso), "um item pendente só: o da primeira vez fechou"

    async def test_ultima_tentativa_interrompida_tambem_volta(
        self, cliente, sessao_db, cenario
    ) -> None:
        """O worker parou no meio da última: a rodada seguinte fecha como falha, sem enviar."""
        await sessao_db.execute(update(WebhookDelivery).values(tentativas=MAX_TENTATIVAS))
        await sessao_db.commit()
        assert await _rodar(204) == []

        await self._reprocessar(cliente, cenario)

        assert [url for url, _ in await _rodar(204)] == [URL_TENANT]


class TestPelaPlataforma:
    @pytest.mark.parametrize("destino", [URL_TENANT, URL_VINCULADO])
    async def test_replay_da_fila_morta_envia_de_novo(
        self, cliente, sessao_db, cenario, destino
    ) -> None:
        await _esgotar(sessao_db)
        aviso = cenario["entregas"][destino]
        item = await _item(sessao_db, aviso)

        resposta = await _replay(cliente, cenario, item)

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["status"] == "reprocessado"
        assert await _rodar(204) == [(destino, str(aviso))]
        assert (await _ler(aviso)).status is StatusWebhook.ENTREGUE
        assert (await _replay(cliente, cenario, item)).status_code == 409, "um item, um replay"

    async def test_esgotou_de_novo_ganha_item_novo(self, cliente, sessao_db, cenario) -> None:
        await _esgotar(sessao_db)
        aviso = cenario["entregas"][URL_TENANT]
        primeiro = await _item(sessao_db, aviso)
        await _replay(cliente, cenario, primeiro)
        await sessao_db.execute(
            update(WebhookDelivery)
            .where(WebhookDelivery.id == aviso)
            .values(tentativas=MAX_TENTATIVAS - 1)
        )
        await sessao_db.commit()

        assert len(await _rodar(500)) == 1

        assert await _item(sessao_db, aviso) != primeiro

    async def test_o_que_ja_esta_na_fila_nao_recomeca(self, cliente, sessao_db, cenario) -> None:
        """O tenant reprocessou antes: o replay só fecha o item, sem zerar o que já foi tentado."""
        await _esgotar(sessao_db)
        aviso = cenario["entregas"][URL_TENANT]
        item = await _item(sessao_db, aviso)
        await sessao_db.execute(
            update(WebhookDelivery)
            .where(WebhookDelivery.id == aviso)
            .values(
                status=StatusWebhook.PENDENTE,
                tentativas=3,
                proxima_tentativa=webhook_service._agora(),
            )
        )
        await sessao_db.commit()

        assert (await _replay(cliente, cenario, item)).status_code == 200

        assert (await _ler(aviso)).tentativas == 3
        assert await _rodar(204) == [(URL_TENANT, str(aviso))]

    async def test_o_que_ja_chegou_nao_sai_de_novo(self, cliente, sessao_db, cenario) -> None:
        await _esgotar(sessao_db)
        aviso = cenario["entregas"][URL_TENANT]
        item = await _item(sessao_db, aviso)
        await sessao_db.execute(
            update(WebhookDelivery)
            .where(WebhookDelivery.id == aviso)
            .values(status=StatusWebhook.ENTREGUE)
        )
        await sessao_db.commit()

        resposta = await _replay(cliente, cenario, item)

        assert resposta.status_code == 409
        assert "já foi entregue ao destino" in resposta.json()["detail"]
        assert await _rodar(204) == []
        assert await _item(sessao_db, aviso) == item, "a recusa não marca o item"

    async def test_vinculo_revogado_recusa_e_nada_sai(self, cliente, sessao_db, cenario) -> None:
        await _esgotar(sessao_db)
        aviso = cenario["entregas"][URL_VINCULADO]
        item = await _item(sessao_db, aviso)
        revogado = await cliente.delete(
            f"/v1/me/vinculos/{cenario['vinculo']['id']}", headers=cenario["tenant"]["cab"]
        )
        assert revogado.status_code == 200

        resposta = await _replay(cliente, cenario, item)

        assert resposta.status_code == 409
        assert "vínculo ativo" in resposta.json()["detail"]
        assert await _rodar(204) == []
        assert (await _ler(aviso)).status is StatusWebhook.FALHOU
        assert await _item(sessao_db, aviso) == item

    @pytest.mark.parametrize("de_quem", ["ninguem", "outro_tenant"])
    async def test_entrega_que_nao_e_do_tenant_do_item_e_recusada(
        self, cliente, sessao_db, cenario, de_quem
    ) -> None:
        await _esgotar(sessao_db)
        outro = await criar_tenant(cliente, await criar_consumidor(cliente, "outro"))
        aviso = {"ninguem": uuid.uuid4(), "outro_tenant": cenario["entregas"][URL_TENANT]}[de_quem]
        item = await dlq_service.enfileirar(
            sessao_db,
            tenant_id=uuid.UUID(outro["id"]),
            consumidor_id=uuid.UUID(cenario["vinculado"]["id"]),
            fila=webhook_service.FILA_DLQ,
            payload={"entrega_id": str(aviso)},
        )
        await sessao_db.commit()

        resposta = await _replay(cliente, {"tenant": outro}, item.id)

        assert resposta.status_code == 409
        assert "não existe mais" in resposta.json()["detail"]
        assert await _rodar(204) == []

    @pytest.mark.parametrize(
        ("estado", "status", "chega"),
        [(StatusWebhook.FALHOU, 200, 1), (StatusWebhook.ENTREGUE, 409, 0)],
    )
    async def test_aviso_do_vinculado_que_virou_entrega_depois(
        self, cliente, sessao_db, cenario, estado, status, chega
    ) -> None:
        """O aviso falhou ao enfileirar e o mesmo fato foi registrado mais tarde: o replay acha a entrega pronta."""
        entrega = await _ler(cenario["entregas"][URL_VINCULADO])
        item = await dlq_service.enfileirar(
            sessao_db,
            tenant_id=entrega.tenant_id,
            consumidor_id=entrega.consumidor_id,
            fila=webhook_service.FILA_AVISO_VINCULADO,
            payload={
                "tipo_evento": entrega.tipo_evento,
                "chave_evento": "nfse:n1",
                "aviso": entrega.payload,
            },
        )
        await sessao_db.execute(
            update(WebhookDelivery).values(
                chave_evento="nfse:n1",
                status=estado,
                tentativas=MAX_TENTATIVAS,
                proxima_tentativa=None,
            )
        )
        await sessao_db.commit()

        assert (await _replay(cliente, cenario, item.id)).status_code == status

        assert await _rodar(204) == [(URL_VINCULADO, str(entrega.id))] * chega
