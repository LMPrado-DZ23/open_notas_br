"""Webhook por consumidor (ADR 0015, 2ª fatia) — PostgreSQL real, endpoint de destino controlado, sem rede.

Regra: o webhook do **tenant** recebe todo aviso do tenant, inclusive dos documentos que um vinculado criou (o dono
dos dados não perde a visão do que acontece nele). O webhook do **consumidor vinculado** recebe, além disso, só os
avisos dos documentos que ele mesmo criou pelo vínculo, enquanto o vínculo estiver ativo, assinados com o segredo
dele. O vinculado nunca recebe aviso de documento do dono.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from app.core.crypto import Cofre, ErroDeCriptografia
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.consumidor import Consumidor
from app.db.models.dlq import ItemDLQ, StatusDLQ
from app.db.models.enums import StatusWebhook
from app.db.models.invoice import Invoice
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.webhooks import service as webhook_service
from app.webhooks import standard
from sqlalchemy import select, text

from tests.consumidor_comum import (
    CAB_ADMIN,
    CORPO_NFSE,
    ajustar_consumidor,
    criar_consumidor,
    criar_tenant,
    ligar_admin,
    preparar_emissao_nfse,
    vincular,
)

URL_TENANT = "https://erp-do-dono.example.com/hook"
URL_VINCULADO = "https://brizu.example.com/hook"


@pytest.fixture
async def cenario(cliente, app_teste):
    ligar_admin(app_teste)
    dono = await criar_consumidor(cliente, f"dono-{uuid.uuid4().hex[:6]}")
    vinculado = await criar_consumidor(cliente, f"vinc-{uuid.uuid4().hex[:6]}")
    tenant = await criar_tenant(cliente, dono, escopos=["leitura", "emissao"])
    await preparar_emissao_nfse(cliente, tenant["cab"])
    hook_tenant = await cliente.post(
        "/v1/me/webhook", json={"url": URL_TENANT}, headers=tenant["cab"]
    )
    assert hook_tenant.status_code == 200, hook_tenant.text
    vinculo = await vincular(cliente, tenant, vinculado, ["leitura", "emissao"])
    hook_vinculado = await cliente.post(
        "/v1/consumidor/webhook", json={"url": URL_VINCULADO}, headers=vinculado["cab"]
    )
    assert hook_vinculado.status_code == 200, hook_vinculado.text
    yield {
        "dono": dono,
        "vinculado": vinculado,
        "tenant": tenant,
        "vinculo": vinculo,
        "segredo_tenant": hook_tenant.json()["segredo"],
        "segredo_vinculado": hook_vinculado.json()["segredo"],
    }
    app_teste.dependency_overrides.clear()


async def _emitir(cliente, cab: dict, chave: str) -> str:
    resposta = await cliente.post(
        "/v1/emissoes", json=CORPO_NFSE, headers={**cab, "Idempotency-Key": chave}
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()["invoice_id"]


async def _entregas(sessao_db) -> list[WebhookDelivery]:
    sessao_db.expire_all()
    return list((await sessao_db.scalars(select(WebhookDelivery))).all())


def _confere(segredo: str, pedido: dict[str, Any]) -> bool:
    try:
        standard.verificar(
            standard.de_bytes(segredo.encode("utf-8")),
            pedido["corpo"],
            entrega_id=pedido["id"],
            timestamp=pedido["timestamp"],
            assinatura=pedido["assinatura"],
        )
    except standard.AssinaturaInvalida:
        return False
    return True


async def _processar(sessao_db, status: int = 200) -> list[dict[str, Any]]:
    recebidos: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recebidos.append(
            {
                "url": str(request.url),
                "corpo": request.content,
                "id": request.headers[standard.CABECALHO_ID],
                "timestamp": request.headers[standard.CABECALHO_TIMESTAMP],
                "assinatura": request.headers[standard.CABECALHO_ASSINATURA],
            }
        )
        return httpx.Response(status)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await webhook_service.processar_pendentes(sessao_db, cliente=http)
    await sessao_db.commit()
    return recebidos


class TestDestino:
    async def test_vinculado_recebe_so_os_avisos_dos_documentos_dele(
        self, cliente, sessao_db, cenario
    ) -> None:
        """Mutações que derrubam: avisar todo vinculado do tenant (sem conferir a origem do documento); listar
        entregas do consumidor sem filtrar pelo consumidor; listar as do tenant sem excluir as do consumidor."""
        nota_do_dono = await _emitir(cliente, cenario["tenant"]["cab"], "wh-dono-1")
        nota_do_vinculado = await _emitir(cliente, cenario["vinculo"]["cab"], "wh-vinc-1")

        entregas = await _entregas(sessao_db)
        do_tenant = [e for e in entregas if e.consumidor_id is None]
        do_vinculado = [e for e in entregas if e.consumidor_id is not None]
        assert sorted(e.payload["invoice_id"] for e in do_tenant) == sorted(
            [nota_do_dono, nota_do_vinculado]
        ), "o tenant recebe os avisos de todos os documentos dele"
        assert [e.payload["invoice_id"] for e in do_vinculado] == [nota_do_vinculado]
        assert do_vinculado[0].consumidor_id == uuid.UUID(cenario["vinculado"]["id"])
        assert do_vinculado[0].url_destino == URL_VINCULADO
        assert {e.url_destino for e in do_tenant} == {URL_TENANT}

        lista_vinculado = await cliente.get(
            "/v1/consumidor/webhook/entregas", headers=cenario["vinculado"]["cab"]
        )
        lista_tenant = await cliente.get(
            "/v1/me/webhook/entregas", headers=cenario["tenant"]["cab"]
        )
        lista_dono = await cliente.get(
            "/v1/consumidor/webhook/entregas", headers=cenario["dono"]["cab"]
        )
        assert [e["id"] for e in lista_vinculado.json()] == [str(do_vinculado[0].id)]
        assert {e["url_destino"] for e in lista_tenant.json()} == {URL_TENANT}
        assert len(lista_tenant.json()) == 2
        assert lista_dono.json() == []

        faturas = {
            str(i.id): i.consumidor_id for i in (await sessao_db.scalars(select(Invoice))).all()
        }
        assert faturas[nota_do_dono] == uuid.UUID(cenario["dono"]["id"])
        assert faturas[nota_do_vinculado] == uuid.UUID(cenario["vinculado"]["id"])

    async def test_cada_destino_assinado_com_o_proprio_segredo(
        self, cliente, sessao_db, cenario
    ) -> None:
        await _emitir(cliente, cenario["vinculo"]["cab"], "wh-vinc-assina")

        recebidos = await _processar(sessao_db)

        por_url = {r["url"]: r for r in recebidos}
        assert set(por_url) == {URL_TENANT, URL_VINCULADO}
        assert _confere(cenario["segredo_vinculado"], por_url[URL_VINCULADO])
        assert not _confere(cenario["segredo_tenant"], por_url[URL_VINCULADO])
        assert _confere(cenario["segredo_tenant"], por_url[URL_TENANT])
        assert not _confere(cenario["segredo_vinculado"], por_url[URL_TENANT])
        assert {e.status for e in await _entregas(sessao_db)} == {StatusWebhook.ENTREGUE}

    async def test_reprocessar_pelo_tenant_nao_alcanca_a_entrega_do_vinculado(
        self, cliente, sessao_db, cenario
    ) -> None:
        await _emitir(cliente, cenario["vinculo"]["cab"], "wh-vinc-reproc")
        do_vinculado = next(e for e in await _entregas(sessao_db) if e.consumidor_id is not None)

        resposta = await cliente.post(
            f"/v2/webhooks/entregas/{do_vinculado.id}/reprocessar", headers=cenario["tenant"]["cab"]
        )

        assert resposta.status_code == 404, resposta.text

    async def test_dono_com_webhook_de_consumidor_nao_recebe_duplicado(
        self, cliente, sessao_db, cenario
    ) -> None:
        configurado = await cliente.post(
            "/v1/consumidor/webhook",
            json={"url": "https://dono-consumidor.example.com/hook"},
            headers=cenario["dono"]["cab"],
        )
        assert configurado.status_code == 200

        await _emitir(cliente, cenario["tenant"]["cab"], "wh-dono-dup")

        entregas = await _entregas(sessao_db)
        assert [e.consumidor_id for e in entregas] == [None], (
            "o dono já recebe no webhook do tenant; o do consumidor é para documento de vínculo"
        )

    async def test_vinculado_sem_webhook_proprio_nao_ganha_entrega(
        self, cliente, sessao_db, cenario
    ) -> None:
        consumidor = await sessao_db.get(Consumidor, uuid.UUID(cenario["vinculado"]["id"]))
        consumidor.webhook_url = None
        await sessao_db.commit()

        await _emitir(cliente, cenario["vinculo"]["cab"], "wh-vinc-sem-hook")

        assert [e.consumidor_id for e in await _entregas(sessao_db)] == [None]

    async def test_tenant_sem_webhook_ainda_entrega_ao_vinculado(
        self, cliente, sessao_db, cenario
    ) -> None:
        tenant = await sessao_db.get(Tenant, uuid.UUID(cenario["tenant"]["id"]))
        invoice_id = await _emitir(cliente, cenario["vinculo"]["cab"], "wh-vinc-so-ele")
        await sessao_db.execute(WebhookDelivery.__table__.delete())
        tenant.webhook_url = None
        await sessao_db.commit()

        devolvida = await webhook_service.enfileirar(
            sessao_db,
            tenant,
            tipo_evento="nfse.autorizada",
            payload={"invoice_id": invoice_id},
            consumidor_origem=uuid.UUID(cenario["vinculado"]["id"]),
        )
        await sessao_db.commit()

        assert devolvida is None, "sem endpoint do tenant, não há entrega do tenant para devolver"
        assert [e.url_destino for e in await _entregas(sessao_db)] == [URL_VINCULADO]

    async def test_mesmo_fato_nao_duplica_por_destino(self, sessao_db, cenario) -> None:
        tenant = await sessao_db.get(Tenant, uuid.UUID(cenario["tenant"]["id"]))
        origem = uuid.UUID(cenario["vinculado"]["id"])
        for _ in range(2):
            await webhook_service.enfileirar(
                sessao_db,
                tenant,
                tipo_evento="nfse.autorizada",
                payload={"chave": "1" * 44, "cstat": "100"},
                consumidor_origem=origem,
            )
        await sessao_db.commit()

        entregas = await _entregas(sessao_db)
        assert sorted(str(e.consumidor_id) for e in entregas) == sorted(["None", str(origem)])


class TestVinculoRevogado:
    async def test_revogar_corta_o_aviso_que_ja_estava_na_fila(
        self, cliente, sessao_db, cenario
    ) -> None:
        """Mutação que derruba: entregar ao consumidor sem conferir o vínculo na hora da entrega."""
        invoice_id = await _emitir(cliente, cenario["vinculo"]["cab"], "wh-vinc-revoga")
        revogado = await cliente.delete(
            f"/v1/me/vinculos/{cenario['vinculo']['id']}", headers=cenario["tenant"]["cab"]
        )
        assert revogado.status_code == 200, revogado.text

        recebidos = await _processar(sessao_db)

        assert [r["url"] for r in recebidos] == [URL_TENANT]
        do_vinculado = next(e for e in await _entregas(sessao_db) if e.consumidor_id is not None)
        assert do_vinculado.status is StatusWebhook.FALHOU
        assert "vínculo do consumidor revogado" in (do_vinculado.ultimo_erro or "")

        tenant = await sessao_db.get(Tenant, uuid.UUID(cenario["tenant"]["id"]))
        await webhook_service.enfileirar(
            sessao_db,
            tenant,
            tipo_evento="nfse.cancelada",
            payload={"invoice_id": invoice_id},
            consumidor_origem=uuid.UUID(cenario["vinculado"]["id"]),
        )
        await sessao_db.commit()
        novas = [e for e in await _entregas(sessao_db) if e.tipo_evento == "nfse.cancelada"]
        assert [e.consumidor_id for e in novas] == [None], (
            "sem vínculo, aviso novo só vai ao tenant"
        )

    async def test_consumidor_suspenso_nao_recebe_o_que_estava_na_fila(
        self, cliente, sessao_db, cenario
    ) -> None:
        """Suspender corta a credencial dele e também os avisos; o do tenant segue."""
        await _emitir(cliente, cenario["vinculo"]["cab"], "wh-vinc-suspenso")
        await ajustar_consumidor(cliente, cenario["vinculado"], status="suspenso")

        recebidos = await _processar(sessao_db)

        assert [r["url"] for r in recebidos] == [URL_TENANT]
        do_vinculado = next(e for e in await _entregas(sessao_db) if e.consumidor_id is not None)
        assert do_vinculado.status is StatusWebhook.FALHOU
        assert "consumidor suspenso" in (do_vinculado.ultimo_erro or "")

    async def test_entrega_cortada_fica_visivel_ao_consumidor_e_ninguem_a_reprocessa(
        self, cliente, sessao_db, cenario
    ) -> None:
        """Decisão conservadora (ADR 0015): a entrega cortada pela revogação é `failed`, sem DLQ e sem caminho de
        reprocesso — nem pelo tenant, nem pelo consumidor, nem com vínculo novo. O consumidor continua vendo a
        própria entrega (URL e estado dele, sem o corpo do aviso). Mutações que derrubam: mandar a cortada para a
        DLQ; o reprocesso do tenant alcançar a entrega do consumidor; vínculo novo reabrir a entrega antiga."""
        await _emitir(cliente, cenario["vinculo"]["cab"], "wh-vinc-revogado-lista")
        revogado = await cliente.delete(
            f"/v1/me/vinculos/{cenario['vinculo']['id']}", headers=cenario["tenant"]["cab"]
        )
        assert revogado.status_code == 200
        await _processar(sessao_db)
        do_vinculado = next(e for e in await _entregas(sessao_db) if e.consumidor_id is not None)
        id_cortada = do_vinculado.id

        lista = await cliente.get(
            "/v1/consumidor/webhook/entregas", headers=cenario["vinculado"]["cab"]
        )
        assert lista.status_code == 200
        assert [(e["id"], e["status"], e["url_destino"]) for e in lista.json()] == [
            (str(do_vinculado.id), StatusWebhook.FALHOU.value, URL_VINCULADO)
        ]
        assert "vínculo do consumidor revogado" in lista.json()[0]["ultimo_erro"]
        assert "payload" not in lista.json()[0]
        dlq_do_vinculado = await sessao_db.scalars(
            select(ItemDLQ).where(ItemDLQ.consumidor_id == uuid.UUID(cenario["vinculado"]["id"]))
        )
        assert dlq_do_vinculado.all() == [], "entrega cortada por revogação não vai para a DLQ"

        pelo_tenant = await cliente.post(
            f"/v2/webhooks/entregas/{do_vinculado.id}/reprocessar", headers=cenario["tenant"]["cab"]
        )
        pela_chave_revogada = await cliente.post(
            f"/v2/webhooks/entregas/{do_vinculado.id}/reprocessar",
            headers=cenario["vinculo"]["cab"],
        )
        pelo_consumidor = await cliente.post(
            f"/v1/consumidor/webhook/entregas/{do_vinculado.id}/reprocessar",
            headers=cenario["vinculado"]["cab"],
        )
        assert (pelo_tenant.status_code, pela_chave_revogada.status_code) == (404, 401)
        assert pelo_consumidor.status_code in (404, 405), "não existe reprocesso pelo consumidor"

        await vincular(cliente, cenario["tenant"], cenario["vinculado"], ["leitura", "emissao"])
        recebidos = await _processar(sessao_db)
        assert recebidos == [], "vínculo novo não reabre aviso cortado"
        sessao_db.expire_all()
        cortada = await sessao_db.get(WebhookDelivery, id_cortada)
        assert cortada is not None and cortada.status is StatusWebhook.FALHOU


class TestCaminhoNovoIsolado:
    async def test_falha_no_aviso_do_vinculado_nao_derruba_a_emissao(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        """Erro de **banco** no caminho do vinculado (aborta a transação sem savepoint): a NFS-e continua gravada e
        o aviso do tenant também; o do vinculado vai para a DLQ dele e o replay da administração o entrega.
        Mutações que derrubam: tirar o `begin_nested` de `_enfileirar_para_vinculado`; não guardar na DLQ; o replay
        não refazer a entrega."""

        async def quebrado(sessao, tenant, consumidor_id):
            await sessao.execute(text("select 1/0"))

        monkeypatch.setattr(webhook_service, "_consumidor_vinculado", quebrado)

        invoice_id = await _emitir(cliente, cenario["vinculo"]["cab"], "wh-vinc-savepoint")
        monkeypatch.undo()

        sessao_db.expire_all()
        fatura = await sessao_db.get(Invoice, uuid.UUID(invoice_id))
        assert fatura is not None and fatura.consumidor_id == uuid.UUID(cenario["vinculado"]["id"])
        entregas = await _entregas(sessao_db)
        assert [(e.consumidor_id, e.payload["invoice_id"]) for e in entregas] == [
            (None, invoice_id)
        ], "o aviso do tenant fica; o do vinculado não virou entrega"
        consultada = await cliente.get(
            f"/v1/emissoes/{invoice_id}", headers=cenario["vinculo"]["cab"]
        )
        assert consultada.status_code == 200

        id_vinculado = uuid.UUID(cenario["vinculado"]["id"])
        itens = (await sessao_db.scalars(select(ItemDLQ))).all()
        assert [(i.fila, i.consumidor_id, i.payload["aviso"]["invoice_id"]) for i in itens] == [
            (webhook_service.FILA_AVISO_VINCULADO, id_vinculado, invoice_id)
        ]
        item_id = itens[0].id

        replay = await cliente.post(
            f"/v1/admin/dlq/{item_id}/replay",
            params={"tenant_id": cenario["tenant"]["id"], "consumidor_id": str(id_vinculado)},
            headers=CAB_ADMIN,
        )
        assert replay.status_code == 200, replay.text
        recebidos = await _processar(sessao_db)
        do_vinculado = [r for r in recebidos if r["url"] == URL_VINCULADO]
        assert len(do_vinculado) == 1, "o replay da administração entrega o aviso ao vinculado"
        assert _confere(cenario["segredo_vinculado"], do_vinculado[0])
        assert invoice_id.encode() in do_vinculado[0]["corpo"]

        de_novo = await cliente.post(
            f"/v1/admin/dlq/{item_id}/replay",
            params={"tenant_id": cenario["tenant"]["id"]},
            headers=CAB_ADMIN,
        )
        assert de_novo.status_code == 409, "replay duplo reenviaria o aviso"

    async def test_replay_do_aviso_com_vinculo_revogado_e_recusado_e_nada_muda(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        async def quebrado(sessao, tenant, consumidor_id):
            await sessao.execute(text("select 1/0"))

        monkeypatch.setattr(webhook_service, "_consumidor_vinculado", quebrado)
        await _emitir(cliente, cenario["vinculo"]["cab"], "wh-vinc-replay-revogado")
        monkeypatch.undo()
        revogado = await cliente.delete(
            f"/v1/me/vinculos/{cenario['vinculo']['id']}", headers=cenario["tenant"]["cab"]
        )
        assert revogado.status_code == 200
        item = await sessao_db.scalar(select(ItemDLQ))
        assert item is not None
        item_id = item.id

        replay = await cliente.post(
            f"/v1/admin/dlq/{item_id}/replay",
            params={"tenant_id": cenario["tenant"]["id"]},
            headers=CAB_ADMIN,
        )

        assert replay.status_code == 409
        assert "vínculo ativo" in replay.json()["detail"]
        sessao_db.expire_all()
        intacto = await sessao_db.get(ItemDLQ, item_id)
        assert intacto is not None and intacto.status is StatusDLQ.PENDENTE
        assert [e.consumidor_id for e in await _entregas(sessao_db)] == [None]

    async def test_se_ate_a_dlq_falha_fica_o_log_e_a_emissao_nao_cai(
        self, cliente, sessao_db, cenario, monkeypatch, caplog
    ) -> None:
        from app.worker import dlq as dlq_service

        async def quebrado(sessao, tenant, consumidor_id):
            await sessao.execute(text("select 1/0"))

        async def dlq_quebrada(sessao, **_dados):
            await sessao.execute(text("select 1/0"))

        monkeypatch.setattr(webhook_service, "_consumidor_vinculado", quebrado)
        monkeypatch.setattr(dlq_service, "enfileirar", dlq_quebrada)

        with caplog.at_level("ERROR", logger="app.webhooks.service"):
            invoice_id = await _emitir(cliente, cenario["vinculo"]["cab"], "wh-vinc-sem-dlq")

        assert [r.getMessage() for r in caplog.records if r.name == "app.webhooks.service"] == [
            "webhook_vinculado_perdido"
        ]
        sessao_db.expire_all()
        assert await sessao_db.get(Invoice, uuid.UUID(invoice_id)) is not None
        assert (await sessao_db.scalars(select(ItemDLQ))).all() == []

    async def test_tenant_sem_endpoint_registra_quem_ficou_sem_e_o_vinculado_recebe(
        self, sessao_db, cenario, caplog
    ) -> None:
        tenant = await sessao_db.get(Tenant, uuid.UUID(cenario["tenant"]["id"]))
        tenant.webhook_url = None
        await sessao_db.commit()

        with caplog.at_level("INFO", logger="app.webhooks.service"):
            devolvida = await webhook_service.enfileirar(
                sessao_db,
                tenant,
                tipo_evento="nfse.autorizada",
                payload={"chave": "2" * 44, "cstat": "100"},
                consumidor_origem=uuid.UUID(cenario["vinculado"]["id"]),
            )
        await sessao_db.commit()

        assert devolvida is None, "o retorno é a entrega do tenant, que não existe"
        sem_endpoint = [r for r in caplog.records if r.getMessage() == "webhook_sem_endpoint"]
        assert [getattr(r, "titular", None) for r in sem_endpoint] == ["tenant"]
        assert [e.url_destino for e in await _entregas(sessao_db)] == [URL_VINCULADO]


class TestSegredoEDLQ:
    async def test_segredo_do_consumidor_selado_com_contexto_proprio(
        self, sessao_db, cenario
    ) -> None:
        from app.core.config import get_settings

        consumidor = await sessao_db.get(Consumidor, uuid.UUID(cenario["vinculado"]["id"]))
        selado = consumidor.webhook_secret_selado
        assert selado is not None
        assert cenario["segredo_vinculado"].encode() not in selado
        assert webhook_service.obter_segredo(consumidor) == cenario["segredo_vinculado"].encode()
        cofre = Cofre(get_settings().master_key())
        with pytest.raises(ErroDeCriptografia):
            cofre.abrir(selado, aad=f"tenant:{consumidor.id}:webhook".encode())

    async def test_falha_definitiva_vai_para_a_dlq_do_dono_do_endpoint(
        self, cliente, sessao_db, cenario
    ) -> None:
        await _emitir(cliente, cenario["vinculo"]["cab"], "wh-vinc-dlq")

        await _processar(sessao_db, status=410)

        itens = {
            i.payload["url_destino"]: i for i in (await sessao_db.scalars(select(ItemDLQ))).all()
        }
        assert itens[URL_VINCULADO].consumidor_id == uuid.UUID(cenario["vinculado"]["id"])
        assert itens[URL_TENANT].consumidor_id == uuid.UUID(cenario["dono"]["id"])

    async def test_consumidor_sem_segredo_ou_com_segredo_ilegivel_falha_sem_enviar(
        self, cliente, sessao_db, cenario
    ) -> None:
        await _emitir(cliente, cenario["vinculo"]["cab"], "wh-vinc-segredo")
        do_vinculado = next(e for e in await _entregas(sessao_db) if e.consumidor_id is not None)
        consumidor = await sessao_db.get(Consumidor, uuid.UUID(cenario["vinculado"]["id"]))

        consumidor.webhook_secret_selado = b"lixo-que-nao-abre"
        await sessao_db.flush()
        ilegivel = await webhook_service.entregar(sessao_db, do_vinculado)
        assert ilegivel.status is StatusWebhook.FALHOU
        assert "POST /v1/consumidor/webhook" in (ilegivel.ultimo_erro or "")

        consumidor.webhook_secret_selado = None
        do_vinculado.status = StatusWebhook.PENDENTE
        await sessao_db.flush()
        sem_segredo = await webhook_service.entregar(sessao_db, do_vinculado)
        assert sem_segredo.ultimo_erro == "consumidor sem segredo de webhook configurado"


class TestConfiguracao:
    async def test_ciclo_de_configuracao_e_rotacao(self, cliente, sessao_db, cenario) -> None:
        cab = cenario["vinculado"]["cab"]

        lido = await cliente.get("/v1/consumidor/webhook", headers=cab)
        de_novo = await cliente.post(
            "/v1/consumidor/webhook", json={"url": URL_VINCULADO}, headers=cab
        )
        rotacionado = await cliente.post(
            "/v1/consumidor/webhook",
            json={"url": URL_VINCULADO, "rotacionar_segredo": True},
            headers=cab,
        )
        confirmada = await cliente.post("/v1/consumidor/webhook/confirmar-rotacao", headers=cab)
        sem_rotacao = await cliente.post("/v1/consumidor/webhook/confirmar-rotacao", headers=cab)

        assert lido.json() == {
            "url": URL_VINCULADO,
            "tem_segredo": True,
            "segredo": None,
            "aviso": "o segredo não é recuperável; rotacione se perdeu",
        }
        assert de_novo.json()["segredo"] is None
        novo = rotacionado.json()["segredo"]
        assert novo and novo != cenario["segredo_vinculado"]
        assert confirmada.json()["aviso"].startswith("segredo anterior descartado")
        assert sem_rotacao.json()["aviso"] == "não havia rotação em andamento"
        acoes = (
            await sessao_db.scalars(
                select(AuditoriaEvento.resultado).where(
                    AuditoriaEvento.acao == "consumidor.webhook.configurar",
                    AuditoriaEvento.consumidor_id == uuid.UUID(cenario["vinculado"]["id"]),
                )
            )
        ).all()
        assert sorted(acoes) == ["configurado", "configurado", "rotacionado"]
        confirmacoes = (
            await sessao_db.scalars(
                select(AuditoriaEvento.resultado)
                .where(
                    AuditoriaEvento.acao == "consumidor.webhook.confirmar_rotacao",
                    AuditoriaEvento.consumidor_id == uuid.UUID(cenario["vinculado"]["id"]),
                )
                .order_by(AuditoriaEvento.criado_em)
            )
        ).all()
        assert list(confirmacoes) == ["confirmada", "sem_rotacao"], (
            "descartar o segredo anterior fica na trilha"
        )

    @pytest.mark.parametrize(
        "url",
        [
            "ftp://brizu.example.com/hook",
            "http://localhost:8080/hook",
            "http://127.0.0.1:8080/hook",
            "http://2130706433/hook",
            "http://0x7f.0.0.1/hook",
            "http://[::1]/hook",
            "http://[::ffff:127.0.0.1]/hook",
            "http://10.0.0.5/hook",
            "http://192.168.1.10/hook",
            "http://169.254.169.254/latest/meta-data",
            "http://100.100.100.200/hook",
            "http://servico.internal/hook",
            "http://nas.local/hook",
        ],
    )
    async def test_destino_interno_e_recusado(self, cliente, sessao_db, cenario, url) -> None:
        """Mesma validação anti-SSRF do webhook do tenant (`configurar_endpoint` é o mesmo): esquema, loopback,
        privado, link-local/metadata, CGNAT e nome interno. A URL anterior não muda."""
        resposta = await cliente.post(
            "/v1/consumidor/webhook", json={"url": url}, headers=cenario["vinculado"]["cab"]
        )

        assert resposta.status_code == 422, resposta.text
        sessao_db.expire_all()
        consumidor = await sessao_db.get(Consumidor, uuid.UUID(cenario["vinculado"]["id"]))
        assert consumidor is not None and consumidor.webhook_url == URL_VINCULADO

    async def test_nome_que_resolve_para_interno_e_recusado(
        self, cliente, cenario, monkeypatch
    ) -> None:
        async def aponta_para_metadata(host: str) -> list[str]:
            return ["169.254.169.254"]

        monkeypatch.setattr(webhook_service, "resolver_nome", aponta_para_metadata)

        resposta = await cliente.post(
            "/v1/consumidor/webhook",
            json={"url": "https://rebind.example.com/hook"},
            headers=cenario["vinculado"]["cab"],
        )

        assert resposta.status_code == 422
        assert "resolvido de rebind.example.com" in resposta.text

    async def test_entrega_ao_consumidor_nao_segue_redirect_e_revalida_o_destino(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        """O cliente HTTP da entrega nasce sem seguir redirect, e 3xx é falha; destino interno gravado (linha antiga)
        é recusado na hora da entrega, sem requisição."""
        await _emitir(cliente, cenario["vinculo"]["cab"], "wh-vinc-redirect")
        do_vinculado = next(e for e in await _entregas(sessao_db) if e.consumidor_id is not None)
        pedidos: list[str] = []
        configuracoes: list[dict[str, Any]] = []
        cliente_real = httpx.AsyncClient

        def handler(request: httpx.Request) -> httpx.Response:
            pedidos.append(str(request.url))
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest"})

        def fabrica(**opcoes: Any) -> httpx.AsyncClient:
            configuracoes.append(opcoes)
            return cliente_real(**{**opcoes, "transport": httpx.MockTransport(handler)})

        monkeypatch.setattr(webhook_service.httpx, "AsyncClient", fabrica)

        redirecionada = await webhook_service.entregar(sessao_db, do_vinculado)

        assert [c["follow_redirects"] for c in configuracoes] == [False]
        assert pedidos == [URL_VINCULADO], "o redirect para o metadata não é seguido"
        assert redirecionada.status is not StatusWebhook.ENTREGUE
        assert redirecionada.codigo_http == 302

        redirecionada.url_destino = "http://127.0.0.1/hook"
        redirecionada.status = StatusWebhook.PENDENTE
        await sessao_db.flush()
        recusada = await webhook_service.entregar(sessao_db, redirecionada)

        assert recusada.status is StatusWebhook.FALHOU
        assert pedidos == [URL_VINCULADO], "destino interno não recebe requisição"

    async def test_configurar_exige_o_escopo_webhooks(self, cliente, cenario) -> None:
        so_leitura = await criar_consumidor(cliente, escopos=["leitura"])

        lido = await cliente.get("/v1/consumidor/webhook", headers=so_leitura["cab"])
        recusado = await cliente.post(
            "/v1/consumidor/webhook", json={"url": URL_VINCULADO}, headers=so_leitura["cab"]
        )

        assert lido.status_code == 200
        assert lido.json()["url"] is None and lido.json()["tem_segredo"] is False
        assert recusado.status_code == 403
        assert recusado.json()["codigo"] == "ESCOPO_INSUFICIENTE"
