"""Isolamento cruzado em filas e na DLQ (ADR 0015, 2ª fatia) — PostgreSQL real, worker de verdade, sem rede.

Filas do sistema: o lote (`batch_jobs`, processado pelo worker `processar_lote`), a entrega de webhook
(`webhook_deliveries`, ver `test_consumidores_webhook.py`) e a DLQ (`dlq`). O que se prova aqui:

1. o trabalho assíncrono carrega o consumidor que o originou (`batch_jobs.consumidor_id`, `dlq.consumidor_id`);
2. o worker restaura esse consumidor antes de processar: as faturas criadas e a trilha (`lote.processar`) ficam
   atribuídas a quem pediu, e o contexto volta ao que era depois;
3. processar o lote de A não toca o lote nem os documentos de B;
4. o replay de DLQ (serviço e rota de plataforma) não alcança nem expõe item de outro tenant, e — com o consumidor
   informado — nem item de outro consumidor no mesmo tenant.
"""

from __future__ import annotations

import uuid

import pytest
from app.batches import service as lote_service
from app.consumidores import contexto as contexto_consumidor
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.dlq import ItemDLQ, StatusDLQ
from app.db.models.enums import StatusLote
from app.db.models.invoice import Invoice
from app.db.models.ops import BatchJob
from app.worker import dlq as dlq_service
from app.worker import main as worker
from app.worker.tarefas import executar_com_dlq
from sqlalchemy import select

from tests.consumidor_comum import (
    CAB_ADMIN,
    criar_consumidor,
    criar_tenant,
    ligar_admin,
    preparar_emissao_nfse,
    vincular,
)
from tests.test_lotes import csv_de


@pytest.fixture
async def cenario(cliente, app_teste):
    """A dono do tenant TA (com o vinculado C), B dono do TB. Todos prontos para emitir NFS-e com o mock."""
    ligar_admin(app_teste)
    a = await criar_consumidor(cliente, f"fila-a-{uuid.uuid4().hex[:6]}")
    b = await criar_consumidor(cliente, f"fila-b-{uuid.uuid4().hex[:6]}")
    c = await criar_consumidor(cliente, f"fila-c-{uuid.uuid4().hex[:6]}")
    tenant_a = await criar_tenant(cliente, a, escopos=["leitura", "emissao"])
    tenant_b = await criar_tenant(cliente, b, escopos=["leitura", "emissao"])
    for tenant in (tenant_a, tenant_b):
        await preparar_emissao_nfse(cliente, tenant["cab"])
    vinculo_c = await vincular(cliente, tenant_a, c, ["leitura", "emissao"])
    yield {"a": a, "b": b, "c": c, "ta": tenant_a, "tb": tenant_b, "vinculo_c": vinculo_c}
    app_teste.dependency_overrides.clear()


async def _criar_lote(cliente, cab: dict, chave: str) -> str:
    resposta = await cliente.post(
        "/v1/lotes",
        files={"arquivo": ("l.csv", csv_de(f"{chave},10.00,Servico de lote,,,"), "text/csv")},
        headers=cab,
    )
    assert resposta.status_code == 200, resposta.text
    return resposta.json()["id"]


class TestLoteNoWorker:
    async def test_o_lote_do_vinculado_roda_com_o_dono_do_tenant_no_contexto(
        self, cliente, cenario, monkeypatch
    ) -> None:
        lote = await _criar_lote(cliente, cenario["vinculo_c"]["cab"], "fila-dono-001")
        vistos = []

        async def ver(*_args, **_nomeados) -> None:
            vistos.append((contexto_consumidor.atual(), contexto_consumidor.dono_atual()))

        monkeypatch.setattr(lote_service, "processar", ver)

        await worker.processar_lote({}, lote)

        assert vistos == [(uuid.UUID(cenario["c"]["id"]), uuid.UUID(cenario["a"]["id"]))]
        assert contexto_consumidor.dono_atual() is None

    async def test_worker_atribui_o_processamento_a_quem_criou_o_lote(
        self, cliente, sessao_db, cenario
    ) -> None:
        """Mutação que derruba: processar sem restaurar o consumidor do lote no contexto."""
        lote_c = await _criar_lote(cliente, cenario["vinculo_c"]["cab"], "fila-c-001")
        lote_b = await _criar_lote(cliente, cenario["tb"]["cab"], "fila-b-001")
        id_c = uuid.UUID(cenario["c"]["id"])

        job_c = await sessao_db.get(BatchJob, uuid.UUID(lote_c))
        assert job_c is not None and job_c.consumidor_id == id_c

        saida = await worker.processar_lote({}, lote_c)

        assert "1 sucesso" in saida
        assert contexto_consumidor.atual() is None, (
            "o contexto do lote não vaza para o trabalho seguinte"
        )
        sessao_db.expire_all()
        faturas = (
            await sessao_db.scalars(select(Invoice).where(Invoice.idempotency_key == "fila-c-001"))
        ).all()
        assert [f.consumidor_id for f in faturas] == [id_c]
        trilha = (
            await sessao_db.scalars(
                select(AuditoriaEvento).where(AuditoriaEvento.acao == "lote.processar")
            )
        ).all()
        assert [(t.recurso_id, t.consumidor_id, t.tenant_id) for t in trilha] == [
            (lote_c, id_c, uuid.UUID(cenario["ta"]["id"]))
        ]
        # `StatusLote` é `StrEnum`: a trilha grava o valor (`completed`), não `StatusLote.CONCLUIDO`.
        assert [t.resultado for t in trilha] == [StatusLote.CONCLUIDO.value] == ["completed"]

        job_b = await sessao_db.get(BatchJob, uuid.UUID(lote_b))
        assert job_b is not None
        assert job_b.status is StatusLote.PENDENTE, (
            "o lote de B não foi tocado pelo processamento de A"
        )
        assert job_b.consumidor_id == uuid.UUID(cenario["b"]["id"])
        de_b = await sessao_db.scalars(
            select(Invoice).where(Invoice.tenant_id == uuid.UUID(cenario["tb"]["id"]))
        )
        assert de_b.all() == []

    async def test_lote_processado_na_requisicao_tambem_atribui(
        self, cliente, sessao_db, cenario
    ) -> None:
        resposta = await cliente.post(
            "/v1/lotes?processar_agora=true",
            files={"arquivo": ("l.csv", csv_de("fila-a-agora,10.00,Servico,,,"), "text/csv")},
            headers=cenario["ta"]["cab"],
        )
        assert resposta.status_code == 200, resposta.text

        fatura = await sessao_db.scalar(
            select(Invoice).where(Invoice.idempotency_key == "fila-a-agora")
        )
        assert fatura is not None and fatura.consumidor_id == uuid.UUID(cenario["a"]["id"])


async def _item(
    sessao_db, tenant_id: str, consumidor_id: str, fila: str = "emitir_nfse"
) -> ItemDLQ:
    with contexto_consumidor.usando(uuid.UUID(consumidor_id), uuid.UUID(tenant_id)):
        item = await dlq_service.enfileirar(
            sessao_db, tenant_id=uuid.UUID(tenant_id), fila=fila, payload={"ref": consumidor_id}
        )
    await sessao_db.commit()
    return item


async def _foto(sessao_db) -> dict[uuid.UUID, tuple]:
    sessao_db.expire_all()
    return {
        i.id: (i.status, i.tentativas, i.reprocessado_em, i.consumidor_id)
        for i in (await sessao_db.scalars(select(ItemDLQ))).all()
    }


class TestDLQ:
    async def test_item_nasce_com_o_consumidor_do_contexto_ou_o_informado(
        self, sessao_db, cenario
    ) -> None:
        do_contexto = await _item(sessao_db, cenario["ta"]["id"], cenario["c"]["id"])
        explicito = await dlq_service.enfileirar(
            sessao_db,
            tenant_id=uuid.UUID(cenario["ta"]["id"]),
            fila="webhook",
            payload={},
            consumidor_id=uuid.UUID(cenario["a"]["id"]),
        )

        assert do_contexto.consumidor_id == uuid.UUID(cenario["c"]["id"])
        assert explicito.consumidor_id == uuid.UUID(cenario["a"]["id"])

    async def test_tarefa_que_cai_na_dlq_leva_o_consumidor_do_trabalho(
        self, sessao_db, cenario
    ) -> None:
        async def falha() -> None:
            raise ValueError("rejeicao definitiva")

        with contexto_consumidor.usando(
            uuid.UUID(cenario["c"]["id"]), uuid.UUID(cenario["ta"]["id"])
        ):
            resultado = await executar_com_dlq(
                sessao_db,
                tenant_id=uuid.UUID(cenario["ta"]["id"]),
                fila="emitir_nfse",
                payload={},
                tarefa=falha,
            )

        item = await sessao_db.get(ItemDLQ, resultado.dlq_id)
        assert item is not None and item.consumidor_id == uuid.UUID(cenario["c"]["id"])

    async def test_servico_nao_alcanca_item_de_outro_tenant_nem_de_outro_consumidor(
        self, sessao_db, cenario
    ) -> None:
        """Mutação que derruba: `por_id` sem o filtro de consumidor."""
        item_b = await _item(sessao_db, cenario["tb"]["id"], cenario["b"]["id"])
        item_c = await _item(sessao_db, cenario["ta"]["id"], cenario["c"]["id"])
        item_a = await _item(sessao_db, cenario["ta"]["id"], cenario["a"]["id"])
        antes = await _foto(sessao_db)
        ta, a = uuid.UUID(cenario["ta"]["id"]), uuid.UUID(cenario["a"]["id"])

        for tenant_id, item_id, consumidor_id in (
            (ta, item_b.id, None),
            (ta, item_c.id, a),
        ):
            with pytest.raises(dlq_service.ErroDLQ, match="não encontrado"):
                await dlq_service.preparar_replay(
                    sessao_db, tenant_id=tenant_id, item_id=item_id, consumidor_id=consumidor_id
                )
        await sessao_db.rollback()
        assert await _foto(sessao_db) == antes

        de_a = await dlq_service.listar(sessao_db, tenant_id=ta, consumidor_id=a)
        do_tenant = await dlq_service.listar(
            sessao_db, tenant_id=ta, consumidor_id=dlq_service.QUALQUER_CONSUMIDOR
        )
        assert [i.id for i in de_a] == [item_a.id]
        assert {i.id for i in do_tenant} == {item_a.id, item_c.id}

    def test_so_rota_de_plataforma_chama_a_dlq(self) -> None:
        """Sem filtro de consumidor (`QUALQUER_CONSUMIDOR`) só a administração da plataforma: nenhuma rota alcançável
        por chave de tenant, credencial de vínculo ou de consumidor usa o serviço da DLQ. Mutação que derruba: rota
        nova de tenant/consumidor que importe `app.worker.dlq` sem a dependência do operador da plataforma."""
        import importlib
        import pkgutil

        import app.api
        from app.api.admin_operador import exigir_operador_da_plataforma
        from fastapi import APIRouter
        from fastapi.routing import APIRoute

        rotas_da_dlq: list[APIRoute] = []
        for info in pkgutil.walk_packages(app.api.__path__, "app.api."):
            modulo = importlib.import_module(info.name)
            if dlq_service not in vars(modulo).values():
                continue
            for roteador in vars(modulo).values():
                if isinstance(roteador, APIRouter):
                    rotas_da_dlq += [r for r in roteador.routes if isinstance(r, APIRoute)]

        assert any(r.path == "/admin/dlq/{item_id}/replay" for r in rotas_da_dlq), (
            "o inventário precisa enxergar ao menos a rota de replay"
        )
        for rota in rotas_da_dlq:
            dependencias = {dep.call for dep in rota.dependant.dependencies}
            assert exigir_operador_da_plataforma in dependencias, rota.path
            assert rota.path.startswith("/admin/"), rota.path

    async def test_rota_de_replay_da_plataforma_isola_tenant_e_consumidor(
        self, cliente, sessao_db, cenario
    ) -> None:
        id_b = (await _item(sessao_db, cenario["tb"]["id"], cenario["b"]["id"])).id
        id_c = (await _item(sessao_db, cenario["ta"]["id"], cenario["c"]["id"])).id
        antes = await _foto(sessao_db)

        def replay(item_id: uuid.UUID, tenant: str, consumidor: str | None = None):
            params = {"tenant_id": tenant}
            if consumidor:
                params["consumidor_id"] = consumidor
            return cliente.post(f"/v1/admin/dlq/{item_id}/replay", params=params, headers=CAB_ADMIN)

        alheio = await replay(id_b, cenario["ta"]["id"])
        outro_consumidor = await replay(id_c, cenario["ta"]["id"], cenario["a"]["id"])
        inexistente = await cliente.post(
            f"/v1/admin/dlq/{uuid.uuid4()}/replay",
            params={"tenant_id": cenario["ta"]["id"]},
            headers=CAB_ADMIN,
        )

        for resposta in (alheio, outro_consumidor):
            assert resposta.status_code == 409, resposta.text
            assert resposta.json()["detail"] == inexistente.json()["detail"]
            assert str(id_b) not in resposta.text and str(id_c) not in resposta.text
            assert (
                cenario["b"]["id"] not in resposta.text and cenario["c"]["id"] not in resposta.text
            )
        assert await _foto(sessao_db) == antes, "a tentativa não pode tocar o item de ninguém"

        proprio = await replay(id_c, cenario["ta"]["id"], cenario["c"]["id"])
        assert proprio.status_code == 200, proprio.text
        assert proprio.json()["consumidor_id"] == cenario["c"]["id"]
        sessao_db.expire_all()
        reprocessado = await sessao_db.get(ItemDLQ, id_c)
        assert reprocessado is not None and reprocessado.status is StatusDLQ.REPROCESSADO
        intacto = await sessao_db.get(ItemDLQ, id_b)
        assert intacto is not None and intacto.status is StatusDLQ.PENDENTE
        trilha = await sessao_db.scalar(
            select(AuditoriaEvento).where(AuditoriaEvento.acao == "dlq.replay")
        )
        assert trilha is not None and trilha.consumidor_id == uuid.UUID(cenario["c"]["id"])
