"""O aviso esgotado e o item dele na DLQ andam juntos: a tabela inteira de estado da entrega, estado do item e quem age.

Uma linha por combinação, com o desfecho escrito. O invariante das linhas: item pendente sempre tem saída, e o que voltou para a
fila ou chegou não deixa item pendente, que manteria o alerta `FilaMortaComItens` aceso.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from app.core.config import get_settings
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.dlq import ItemDLQ, StatusDLQ
from app.db.models.enums import StatusWebhook
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.webhooks import service as webhook_service
from app.webhooks.service import MAX_TENTATIVAS
from app.worker import dlq as dlq_service
from sqlalchemy import delete, select, text, update

from tests import test_webhook_reentrega as reentrega
from tests.consumidor_comum import CAB_ADMIN, ajustar_consumidor
from tests.test_identidade_api import AUDIENCE, ISSUER, PUBLICA, _vincular, token
from tests.test_webhook_reentrega import URL_TENANT, URL_VINCULADO, _replay, _rodar

cenario = reentrega.cenario

PENDENTE, REPROCESSADO, DESCARTADO = StatusDLQ
FILA, CHEGOU, FALHOU, ESGOTADO = StatusWebhook

#: Estado da entrega. `apagada`: a linha não existe mais; `revogada`: era do vinculado, e o vínculo acabou;
#: `fila_revogada`: o vínculo acabou com o aviso ainda na fila (por exemplo, depois de um replay); `suspensa` e
#: `fila_suspensa`: o mesmo com o consumidor suspenso, que pode ser reativado.
ENTREGAS = (
    "fila",
    "chegou",
    "falhou",
    "esgotado",
    "apagada",
    "revogada",
    "fila_revogada",
    "suspensa",
    "fila_suspensa",
)
_ESTADO = {
    "fila": FILA,
    "chegou": CHEGOU,
    "falhou": FALHOU,
    "esgotado": ESGOTADO,
    "apagada": None,
    "revogada": FALHOU,
    "fila_revogada": FILA,
    "suspensa": FALHOU,
    "fila_suspensa": FILA,
}

#: Com o item **pendente**: (quem age, entrega) -> (HTTP, entrega depois, itens depois).
#: `worker_ok`: a rodada em que o destino responde 204; `worker_erro`: a última tentativa, em que responde 500;
#: `worker_recusa`: a rodada em que o próprio motor recusa o destino, sem enviar.
ITEM_PENDENTE: dict[tuple[str, str], tuple[int | None, StatusWebhook | None, list[StatusDLQ]]] = {
    ("tenant", "fila"): (200, FILA, [PENDENTE]),
    ("tenant", "chegou"): (200, CHEGOU, [PENDENTE]),
    ("tenant", "falhou"): (200, FILA, [REPROCESSADO]),
    ("tenant", "esgotado"): (200, FILA, [REPROCESSADO]),
    ("tenant", "apagada"): (404, None, [PENDENTE]),
    ("tenant", "revogada"): (404, FALHOU, [PENDENTE]),
    ("tenant", "fila_revogada"): (404, FILA, [PENDENTE]),
    ("tenant", "suspensa"): (404, FALHOU, [PENDENTE]),
    ("tenant", "fila_suspensa"): (404, FILA, [PENDENTE]),
    ("replay", "fila"): (200, FILA, [REPROCESSADO]),
    ("replay", "chegou"): (409, CHEGOU, [PENDENTE]),
    ("replay", "falhou"): (200, FILA, [REPROCESSADO]),
    ("replay", "esgotado"): (200, FILA, [REPROCESSADO]),
    ("replay", "apagada"): (409, None, [PENDENTE]),
    ("replay", "revogada"): (409, FALHOU, [PENDENTE]),
    ("replay", "fila_revogada"): (409, FILA, [PENDENTE]),
    ("replay", "suspensa"): (409, FALHOU, [PENDENTE]),
    ("replay", "fila_suspensa"): (409, FILA, [PENDENTE]),
    ("descarte", "fila"): (200, FILA, [DESCARTADO]),
    ("descarte", "chegou"): (200, CHEGOU, [DESCARTADO]),
    ("descarte", "falhou"): (200, FALHOU, [DESCARTADO]),
    ("descarte", "esgotado"): (200, ESGOTADO, [DESCARTADO]),
    ("descarte", "apagada"): (200, None, [DESCARTADO]),
    ("descarte", "revogada"): (200, FALHOU, [DESCARTADO]),
    ("descarte", "fila_revogada"): (200, FILA, [DESCARTADO]),
    ("descarte", "suspensa"): (200, FALHOU, [DESCARTADO]),
    ("descarte", "fila_suspensa"): (200, FILA, [DESCARTADO]),
    ("worker_ok", "fila"): (None, CHEGOU, [REPROCESSADO]),
    ("worker_ok", "chegou"): (None, CHEGOU, [PENDENTE]),
    ("worker_ok", "falhou"): (None, FALHOU, [PENDENTE]),
    ("worker_ok", "esgotado"): (None, ESGOTADO, [PENDENTE]),
    ("worker_ok", "apagada"): (None, None, [PENDENTE]),
    ("worker_ok", "revogada"): (None, FALHOU, [PENDENTE]),
    ("worker_ok", "fila_revogada"): (None, FALHOU, [REPROCESSADO]),
    ("worker_ok", "suspensa"): (None, FALHOU, [PENDENTE]),
    ("worker_ok", "fila_suspensa"): (None, FALHOU, [PENDENTE]),
    ("worker_erro", "fila"): (None, FALHOU, [PENDENTE]),
    ("worker_erro", "chegou"): (None, CHEGOU, [PENDENTE]),
    ("worker_erro", "falhou"): (None, FALHOU, [PENDENTE]),
    ("worker_erro", "esgotado"): (None, ESGOTADO, [PENDENTE]),
    ("worker_erro", "apagada"): (None, None, [PENDENTE]),
    ("worker_erro", "revogada"): (None, FALHOU, [PENDENTE]),
    ("worker_erro", "fila_revogada"): (None, FALHOU, [REPROCESSADO]),
    ("worker_erro", "suspensa"): (None, FALHOU, [PENDENTE]),
    ("worker_erro", "fila_suspensa"): (None, FALHOU, [PENDENTE]),
    ("worker_recusa", "fila"): (None, FALHOU, [PENDENTE]),
    ("worker_recusa", "chegou"): (None, CHEGOU, [PENDENTE]),
    ("worker_recusa", "falhou"): (None, FALHOU, [PENDENTE]),
    ("worker_recusa", "esgotado"): (None, ESGOTADO, [PENDENTE]),
    ("worker_recusa", "apagada"): (None, None, [PENDENTE]),
    ("worker_recusa", "revogada"): (None, FALHOU, [PENDENTE]),
    ("worker_recusa", "fila_revogada"): (None, FALHOU, [REPROCESSADO]),
    ("worker_recusa", "suspensa"): (None, FALHOU, [PENDENTE]),
    ("worker_recusa", "fila_suspensa"): (None, FALHOU, [PENDENTE]),
}
AGENTES = ("tenant", "replay", "descarte", "worker_ok", "worker_erro", "worker_recusa")


def _esperado(
    quem: str, entrega: str, item: StatusDLQ
) -> tuple[int | None, StatusWebhook | None, list[StatusDLQ]]:
    """Item encerrado não muda e a administração não age sobre ele; se o aviso esgota de novo, nasce outro item."""
    http, depois, itens = ITEM_PENDENTE[quem, entrega]
    if item is PENDENTE:
        return http, depois, itens
    if quem in ("replay", "descarte"):
        return 409, _ESTADO[entrega], [item]
    volta = (entrega == "fila" and quem in ("worker_erro", "worker_recusa")) or (
        entrega == "fila_suspensa" and quem.startswith("worker")
    )
    return http, depois, [item, PENDENTE] if volta else [item]


async def _montar(cliente, sessao_db, cenario, entrega: str, item: StatusDLQ) -> tuple[Any, Any]:
    destino, outro = URL_TENANT, URL_VINCULADO
    if entrega.endswith("revogada"):
        destino, outro = outro, destino
        revogado = await cliente.delete(
            f"/v1/me/vinculos/{cenario['vinculo']['id']}", headers=cenario["tenant"]["cab"]
        )
        assert revogado.status_code == 200
    if entrega.endswith("suspensa"):
        destino, outro = outro, destino
        await ajustar_consumidor(cliente, cenario["vinculado"], status="suspenso")
    aviso = cenario["entregas"][destino]
    await sessao_db.execute(delete(WebhookDelivery).where(WebhookDelivery.url_destino == outro))
    guardado = await dlq_service.enfileirar(
        sessao_db,
        tenant_id=uuid.UUID(cenario["tenant"]["id"]),
        fila=webhook_service.FILA_DLQ,
        payload={"entrega_id": str(aviso)},
    )
    guardado.status = item
    if _ESTADO[entrega] is None:
        await sessao_db.execute(delete(WebhookDelivery))
    else:
        await sessao_db.execute(
            update(WebhookDelivery).values(
                status=_ESTADO[entrega],
                tentativas=MAX_TENTATIVAS - 1,
                proxima_tentativa=webhook_service._agora() if _ESTADO[entrega] is FILA else None,
            )
        )
    await sessao_db.commit()
    return aviso, guardado.id


async def _descartar(
    cliente, cenario, item: uuid.UUID, motivo: str = "ja_entregue", **parametros: str
) -> httpx.Response:
    resposta: httpx.Response = await cliente.post(
        f"/v1/admin/dlq/{item}/descartar",
        params={"tenant_id": cenario["tenant"]["id"], **parametros},
        json={"motivo": motivo},
        headers=CAB_ADMIN,
    )
    return resposta


async def _estragar(sessao_db, defeito: str) -> None:
    """O que faz o motor recusar o aviso antes de sair."""
    tenants = update(Tenant)
    await sessao_db.execute(
        {
            "destino_interno": update(WebhookDelivery).values(url_destino="https://127.0.0.1/hook"),
            "sem_segredo": tenants.values(webhook_secret_selado=None),
            "segredo_ilegivel": tenants.values(webhook_secret_selado=b"ilegivel"),
        }[defeito]
    )
    await sessao_db.commit()


async def _agir(cliente, cenario, quem: str, aviso: Any, item: Any) -> int | None:
    match quem:
        case "tenant":
            resposta = await cliente.post(
                f"/v2/webhooks/entregas/{aviso}/reprocessar", headers=cenario["tenant"]["cab"]
            )
        case "replay":
            resposta = await _replay(cliente, cenario, item)
        case "descarte":
            resposta = await _descartar(cliente, cenario, item)
        case _:
            await _rodar(204 if quem == "worker_ok" else 500)
            return None
    codigo: int = resposta.status_code
    return codigo


async def _estados(sessao_db) -> tuple[StatusWebhook | None, list[StatusDLQ]]:
    itens = await sessao_db.scalars(select(ItemDLQ.status).order_by(ItemDLQ.created_at))
    return await sessao_db.scalar(select(WebhookDelivery.status)), list(itens)


async def _pendentes_na_metrica(cliente) -> int:
    cliente._transport.app.state.metricas_estado = None  # o `/metrics` guarda a contagem por 5 s
    texto = (await cliente.get("/metrics")).text
    [valor] = [
        linha.rsplit(" ", 1)[1]
        for linha in texto.splitlines()
        if linha.startswith('opennotas_dlq_itens{status="pendente"}')
    ] or ["0"]
    return int(valor)


def test_a_tabela_tem_todas_as_combinacoes() -> None:
    assert set(ITEM_PENDENTE) == {(quem, entrega) for quem in AGENTES for entrega in ENTREGAS}
    assert set(_ESTADO.values()) == {*StatusWebhook, None}


@pytest.mark.parametrize("item", list(StatusDLQ), ids=lambda i: f"item_{i}")
@pytest.mark.parametrize("entrega", ENTREGAS)
@pytest.mark.parametrize("quem", AGENTES)
async def test_tabela(cliente, sessao_db, cenario, quem, entrega, item) -> None:
    aviso, item_id = await _montar(cliente, sessao_db, cenario, entrega, item)
    if quem == "worker_recusa":
        await _estragar(sessao_db, "destino_interno")
    http, entrega_depois, itens_depois = _esperado(quem, entrega, item)

    assert await _agir(cliente, cenario, quem, aviso, item_id) == http

    assert await _estados(sessao_db) == (entrega_depois, itens_depois)
    if itens_depois[-1] is PENDENTE:
        pendente = await sessao_db.scalar(select(ItemDLQ.id).where(ItemDLQ.status == PENDENTE))
        assert (await _descartar(cliente, cenario, pendente)).status_code == 200
    assert await _pendentes_na_metrica(cliente) == 0


async def test_reaberto_pelo_tenant_e_entregue_nao_deixa_item(cliente, sessao_db, cenario) -> None:
    """O caminho comum inteiro, como a documentação manda: esgotou, a empresa reprocessou, chegou."""
    await reentrega._esgotar(sessao_db)
    assert await _pendentes_na_metrica(cliente) == 2
    aviso = cenario["entregas"][URL_TENANT]
    item = await reentrega._item(sessao_db, aviso)

    assert await _agir(cliente, cenario, "tenant", aviso, None) == 200
    assert await _pendentes_na_metrica(cliente) == 1
    assert await _rodar(204) == [(URL_TENANT, str(aviso))]

    fechado = (
        await sessao_db.execute(
            select(ItemDLQ.status, ItemDLQ.tentativas, ItemDLQ.reprocessado_em).where(
                ItemDLQ.id == item
            )
        )
    ).one()
    assert (fechado.status, fechado.tentativas) == (REPROCESSADO, MAX_TENTATIVAS + 1)
    assert fechado.reprocessado_em is not None
    assert await _pendentes_na_metrica(cliente) == 1, "o do vinculado não é do tenant"


@pytest.mark.parametrize(
    "defeito", ["destino_interno", "nome_aponta_para_dentro", "sem_segredo", "segredo_ilegivel"]
)
@pytest.mark.parametrize("ja_esteve", [True, False])
async def test_recusado_antes_de_sair_so_volta_a_dlq_se_ja_esteve_la(
    cliente, sessao_db, cenario, monkeypatch, defeito, ja_esteve
) -> None:
    aviso, _ = await _montar(
        cliente, sessao_db, cenario, "falhou" if ja_esteve else "fila", PENDENTE
    )
    if ja_esteve:
        assert await _agir(cliente, cenario, "tenant", aviso, None) == 200
    else:
        await sessao_db.execute(delete(ItemDLQ))
    if (
        defeito == "nome_aponta_para_dentro"
    ):  # só se descobre ao resolver, com a tentativa já gravada

        async def para_dentro(host: str) -> list[str]:
            return ["127.0.0.1"]

        monkeypatch.setattr(webhook_service, "resolver_nome", para_dentro)
    else:
        await _estragar(sessao_db, defeito)

    assert await _rodar(204) == []

    assert await _estados(sessao_db) == (FALHOU, [REPROCESSADO, PENDENTE] if ja_esteve else [])


async def test_vinculo_revogado_depois_do_replay_e_fim_pretendido(
    cliente, sessao_db, cenario
) -> None:
    """Ninguém mais pode receber o aviso: ele não volta à DLQ, onde seria um alerta sem solução."""
    await reentrega._esgotar(sessao_db)
    aviso = cenario["entregas"][URL_VINCULADO]
    item = await reentrega._item(sessao_db, aviso)
    assert (await _replay(cliente, cenario, item)).status_code == 200
    revogado = await cliente.delete(
        f"/v1/me/vinculos/{cenario['vinculo']['id']}", headers=cenario["tenant"]["cab"]
    )
    assert revogado.status_code == 200

    assert await _rodar(204) == []

    entrega = (
        await sessao_db.execute(
            select(
                WebhookDelivery.status,
                WebhookDelivery.ultimo_erro,
                WebhookDelivery.proxima_tentativa,
            ).where(WebhookDelivery.id == aviso)
        )
    ).one()
    assert (entrega.status, entrega.proxima_tentativa) == (FALHOU, None)
    assert "vínculo do consumidor revogado" in entrega.ultimo_erro
    itens = await sessao_db.scalars(
        select(ItemDLQ.status).where(ItemDLQ.payload["entrega_id"].as_string() == str(aviso))
    )
    assert list(itens) == [REPROCESSADO]
    de_novo = await _replay(cliente, cenario, item)
    assert de_novo.status_code == 409
    assert "já foi reprocessado" in de_novo.json()["detail"]
    assert "vínculo do consumidor revogado" in de_novo.json()["detail"]


async def test_consumidor_suspenso_depois_do_replay_volta_a_dlq_e_sai_ao_ser_reativado(
    cliente, sessao_db, cenario
) -> None:
    """A suspensão se desfaz: o aviso espera na DLQ, e não some do alerta."""
    await reentrega._esgotar(sessao_db)
    aviso = cenario["entregas"][URL_VINCULADO]
    item = await reentrega._item(sessao_db, aviso)
    assert (await _replay(cliente, cenario, item)).status_code == 200
    await ajustar_consumidor(cliente, cenario["vinculado"], status="suspenso")

    assert await _rodar(204) == []

    entrega = (
        await sessao_db.execute(
            select(WebhookDelivery.status, WebhookDelivery.ultimo_erro).where(
                WebhookDelivery.id == aviso
            )
        )
    ).one()
    assert entrega.status is FALHOU
    assert entrega.ultimo_erro.startswith("consumidor suspenso")
    novo = await reentrega._item(sessao_db, aviso)
    assert novo != item
    suspenso = await _replay(cliente, cenario, novo)
    assert suspenso.status_code == 409
    assert "o consumidor está suspenso" in suspenso.json()["detail"]

    await ajustar_consumidor(cliente, cenario["vinculado"], status="ativo")
    assert (await _replay(cliente, cenario, novo)).status_code == 200
    assert await _rodar(204) == [(URL_VINCULADO, str(aviso))]


async def test_so_o_item_do_proprio_aviso_fecha(cliente, sessao_db, cenario) -> None:
    aviso, _ = await _montar(cliente, sessao_db, cenario, "falhou", PENDENTE)
    tenant_id = uuid.UUID(cenario["tenant"]["id"])
    alheios = {
        "outro_aviso": (webhook_service.FILA_DLQ, {"entrega_id": str(uuid.uuid4())}),
        "outra_fila": ("emitir_nfse", {"entrega_id": str(aviso)}),
    }
    for fila, payload in alheios.values():
        await dlq_service.enfileirar(sessao_db, tenant_id=tenant_id, fila=fila, payload=payload)
    await sessao_db.commit()

    assert await _agir(cliente, cenario, "tenant", aviso, None) == 200

    assert await _pendentes_na_metrica(cliente) == 2


class TestDescarte:
    async def test_motivo_e_autor_na_trilha_e_a_resposta_diz_o_item(
        self, cliente, sessao_db, cenario
    ) -> None:
        _, item = await _montar(cliente, sessao_db, cenario, "revogada", PENDENTE)

        resposta = await _descartar(cliente, cenario, item, "vinculo_revogado")

        assert (resposta.json()["id"], resposta.json()["status"]) == (str(item), "descartado")
        [evento] = await sessao_db.scalars(
            select(AuditoriaEvento).where(AuditoriaEvento.acao == "dlq.descartar")
        )
        assert (evento.ator, evento.recurso_id, evento.resultado, evento.detalhe) == (
            "admin",
            str(item),
            "descartado",
            {"motivo": "vinculo_revogado"},
        )

    async def test_a_trilha_diz_qual_pessoa_encerrou_e_quando(
        self, cliente, sessao_db, cenario, app_teste
    ) -> None:
        _, item = await _montar(cliente, sessao_db, cenario, "chegou", PENDENTE)
        tenant = await sessao_db.get(Tenant, uuid.UUID(cenario["tenant"]["id"]))
        pessoa = await _vincular(sessao_db, tenant, sujeito="quem-encerra", papel="SUPER_ADMIN")
        conf = app_teste.dependency_overrides.get(get_settings, get_settings)()
        com_provedor = conf.model_copy(
            update={"oidc_issuer": ISSUER, "oidc_audience": AUDIENCE, "oidc_chave_publica": PUBLICA}
        )
        app_teste.dependency_overrides[get_settings] = lambda: com_provedor
        antes = datetime.now(UTC)

        resposta = await cliente.post(
            f"/v1/admin/dlq/{item}/descartar",
            params={"tenant_id": str(tenant.id)},
            json={"motivo": "ja_entregue"},
            headers={
                "Authorization": f"Bearer {token(str(tenant.id), sujeito='quem-encerra', mfa=True)}"
            },
        )

        assert resposta.status_code == 200, resposta.text
        [evento] = await sessao_db.scalars(
            select(AuditoriaEvento).where(AuditoriaEvento.acao == "dlq.descartar")
        )
        assert (evento.ator, evento.detalhe) == (f"usuario:{pessoa.id}", {"motivo": "ja_entregue"})
        assert timedelta(0) <= evento.criado_em - antes < timedelta(minutes=5)

    @pytest.mark.parametrize("corpo", [{}, {"motivo": "porque sim"}, {"motivo": ""}])
    async def test_sem_motivo_da_lista_nao_encerra(
        self, cliente, sessao_db, cenario, corpo
    ) -> None:
        _, item = await _montar(cliente, sessao_db, cenario, "chegou", PENDENTE)

        resposta = await cliente.post(
            f"/v1/admin/dlq/{item}/descartar",
            params={"tenant_id": cenario["tenant"]["id"]},
            json=corpo,
            headers=CAB_ADMIN,
        )

        assert resposta.status_code == 422
        assert (await _estados(sessao_db))[1] == [PENDENTE]

    async def test_item_alheio_responde_como_o_inexistente(
        self, cliente, sessao_db, cenario
    ) -> None:
        _, item = await _montar(cliente, sessao_db, cenario, "chegou", PENDENTE)
        outro = {"tenant": {"id": str(uuid.uuid4())}}

        recusas = [
            await _descartar(cliente, outro, item),
            await _descartar(cliente, cenario, item, consumidor_id=str(uuid.uuid4())),
            await _descartar(cliente, cenario, uuid.uuid4()),
        ]

        assert {(r.status_code, r.text) for r in recusas} == {(409, recusas[0].text)}
        assert (await _estados(sessao_db))[1] == [PENDENTE]

    async def test_vale_para_outra_fila(self, cliente, sessao_db, cenario) -> None:
        item = await dlq_service.enfileirar(
            sessao_db,
            tenant_id=uuid.UUID(cenario["tenant"]["id"]),
            fila="emitir_nfse",
            payload={},
        )
        await sessao_db.commit()

        assert (await _descartar(cliente, cenario, item.id, "refeito_na_origem")).status_code == 200


class TestSimultaneos:
    @pytest.mark.parametrize("segundo", ["replay", "descarte"])
    async def test_um_so_age_sobre_o_item(self, cliente, sessao_db, cenario, segundo) -> None:
        aviso, item = await _montar(cliente, sessao_db, cenario, "falhou", PENDENTE)

        codigos = await asyncio.gather(
            _agir(cliente, cenario, "replay", aviso, item),
            _agir(cliente, cenario, segundo, aviso, item),
        )

        assert sorted(codigos) == [200, 409]
        acoes = await sessao_db.scalars(
            select(AuditoriaEvento.acao).where(AuditoriaEvento.acao.like("dlq.%"))
        )
        assert len(list(acoes)) == 1, "uma ação, uma linha na trilha"

    async def test_tenant_e_plataforma_ao_mesmo_tempo_nao_se_travam(
        self, cliente, sessao_db, cenario
    ) -> None:
        aviso, item = await _montar(cliente, sessao_db, cenario, "falhou", PENDENTE)

        do_tenant, da_plataforma = await asyncio.gather(
            _agir(cliente, cenario, "tenant", aviso, item),
            _agir(cliente, cenario, "replay", aviso, item),
        )

        assert do_tenant == 200 and da_plataforma in (200, 409)
        assert await _estados(sessao_db) == (FILA, [REPROCESSADO])
        assert await _rodar(204) == [(URL_TENANT, str(aviso))]

    async def test_a_entrega_e_travada_antes_do_item(self, cliente, sessao_db, cenario) -> None:
        """Quem reabre ou entrega trava a entrega e depois o item: a administração na ordem contrária travaria os dois."""
        aviso, item = await _montar(cliente, sessao_db, cenario, "falhou", PENDENTE)
        await sessao_db.execute(
            select(WebhookDelivery.id).where(WebhookDelivery.id == aviso).with_for_update()
        )

        descarte = asyncio.create_task(_agir(cliente, cenario, "descarte", aviso, item))
        esperando = text(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        async with asyncio.timeout(60), obter_sessionmaker()() as outra:
            while not await outra.scalar(esperando):
                await outra.rollback()  # a foto do `pg_stat_activity` vale por transação
                await asyncio.sleep(0.01)
        livre = await sessao_db.scalar(
            select(ItemDLQ.id).where(ItemDLQ.id == item).with_for_update(nowait=True)
        )
        await sessao_db.commit()

        assert livre == item
        assert await descarte == 200
