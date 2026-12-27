"""Entrega de webhook com prazo total, tentativa gravada antes da rede e vagas por tenant e por destino.

O destino é de quem recebe o aviso: ele pode demorar, responder sem fim ou nunca terminar. Nada disso pode prender o
worker, fazer o mesmo aviso sair para sempre ou atrasar o aviso dos outros tenants.

A ordem é imposta por eventos. O único relógio é o prazo da própria entrega, contra um destino que não responde nunca.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from app.core.config import get_settings
from app.db.models.dlq import ItemDLQ
from app.db.models.enums import StatusWebhook
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.webhooks import service as webhook_service
from app.webhooks.service import ENTREGAS_SIMULTANEAS, MAX_TENTATIVAS, processar_pendentes
from app.worker import main as worker_main
from sqlalchemy import select, update

Receptor = Callable[[httpx.Request], Awaitable[httpx.Response]]


async def _enfileirar(cliente, sessao_db, slug: str, url: str, quantos: int) -> list[uuid.UUID]:
    criado = await cliente.post("/v1/tenants", json={"slug": slug, "nome": slug})
    assert criado.status_code == 201, criado.text
    configurado = await cliente.post(
        "/v1/me/webhook", json={"url": url}, headers={"X-API-Key": criado.json()["api_key"]}
    )
    assert configurado.status_code == 200, configurado.text
    tenant = await sessao_db.scalar(select(Tenant).where(Tenant.slug == slug))
    ids = []
    for numero in range(quantos):
        entrega = await webhook_service.enfileirar(
            sessao_db, tenant, tipo_evento="nfse.autorizada", payload={"invoice_id": f"n{numero}"}
        )
        ids.append(entrega.id)
    await sessao_db.commit()
    return ids


async def _rodada(receptor: Receptor, *, limite: int = 50) -> dict[str, int]:
    async with (
        obter_sessionmaker()() as sessao,
        httpx.AsyncClient(transport=httpx.MockTransport(receptor), timeout=None) as http,
    ):
        contagem = await processar_pendentes(sessao, limite=limite, cliente=http)
        await sessao.commit()
        return contagem


async def _ler(entrega_id: uuid.UUID) -> WebhookDelivery:
    async with obter_sessionmaker()() as sessao:
        entrega = await sessao.get(WebhookDelivery, entrega_id)
        assert entrega is not None
        return entrega


async def _nunca(*_: object) -> None:
    await asyncio.Event().wait()


async def _ok(_: httpx.Request) -> httpx.Response:
    return httpx.Response(204)


@pytest.fixture
def prazo_curto(monkeypatch) -> None:
    conf = get_settings().model_copy(update={"webhook_timeout_seconds": 0.2})
    monkeypatch.setattr(webhook_service, "get_settings", lambda: conf)


class TestPrazoTotal:
    async def test_destino_que_nunca_termina_de_responder_vira_falha_retentavel(
        self, cliente, sessao_db, prazo_curto
    ) -> None:
        """O cliente HTTP daqui não tem timeout por operação: quem encerra é o prazo total."""
        [aviso] = await _enfileirar(cliente, sessao_db, "lento", "https://lento.exemplo.com/h", 1)

        async def mudo(_: httpx.Request) -> httpx.Response:
            await _nunca()
            raise AssertionError

        assert await _rodada(mudo) == {"entregues": 0, "pendentes": 1, "falhas": 0}

        entrega = await _ler(aviso)
        assert (entrega.status, entrega.tentativas) == (StatusWebhook.PENDENTE, 1)
        assert entrega.ultimo_erro == "falha de rede: passou de 0.2 s no total"

    async def test_resolver_o_nome_tambem_conta_no_prazo(
        self, cliente, sessao_db, prazo_curto, monkeypatch
    ) -> None:
        [aviso] = await _enfileirar(cliente, sessao_db, "dns", "https://dns.exemplo.com/h", 1)
        monkeypatch.setattr(webhook_service, "resolver_nome", _nunca)

        assert (await _rodada(_ok))["pendentes"] == 1
        assert (await _ler(aviso)).tentativas == 1

    async def test_o_corpo_da_resposta_nao_e_lido(self, cliente, sessao_db) -> None:
        """Nem lido nem descompactado: o status basta, e o corpo pode não ter fim."""
        [aviso] = await _enfileirar(cliente, sessao_db, "corpo", "https://corpo.exemplo.com/h", 1)
        lidos: list[int] = []
        fechados: list[bool] = []

        class SemFim(httpx.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                while True:
                    lidos.append(1)
                    yield b"\x1f\x8b"

            async def aclose(self) -> None:
                fechados.append(True)

        async def receptor(_: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={"content-encoding": "gzip"}, stream=SemFim())

        assert (await _rodada(receptor))["entregues"] == 1
        assert (lidos, fechados) == ([], [True])
        assert (await _ler(aviso)).codigo_http == 200


class TestTentativaAntesDaRede:
    async def test_a_tentativa_ja_esta_gravada_quando_o_pedido_sai(
        self, cliente, sessao_db
    ) -> None:
        [aviso] = await _enfileirar(cliente, sessao_db, "grava", "https://grava.exemplo.com/h", 1)
        vistas: list[int] = []

        async def receptor(_: httpx.Request) -> httpx.Response:
            vistas.append((await _ler(aviso)).tentativas)
            return httpx.Response(500)

        await _rodada(receptor)

        assert vistas == [1]
        assert (await _ler(aviso)).tentativas == 1, "a mesma tentativa não conta duas vezes"

    async def test_cancelada_no_meio_gasta_a_tentativa_e_espera_a_vez_dela(
        self, cliente, sessao_db
    ) -> None:
        [aviso] = await _enfileirar(cliente, sessao_db, "cancela", "https://c.exemplo.com/h", 1)
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(update(WebhookDelivery).values(tentativas=5))
            await sessao.commit()

        async def cancelar(_: httpx.Request) -> httpx.Response:
            raise asyncio.CancelledError

        antes = datetime.now(UTC)
        with pytest.raises(asyncio.CancelledError):
            await _rodada(cancelar)

        entrega = await _ler(aviso)
        assert (entrega.status, entrega.tentativas) == (StatusWebhook.PENDENTE, 6)
        espera = timedelta(seconds=webhook_service.BACKOFF_SEGUNDOS[5])
        assert espera > webhook_service.RESERVA_DE_ENTREGA
        assert entrega.proxima_tentativa is not None
        assert entrega.proxima_tentativa >= antes + espera
        assert not webhook_service._em_voo, "a vaga volta mesmo no cancelamento"

    async def test_ultima_tentativa_interrompida_vai_para_a_dlq_sem_novo_envio(
        self, cliente, sessao_db, monkeypatch
    ) -> None:
        [aviso] = await _enfileirar(cliente, sessao_db, "ultima", "https://u.exemplo.com/h", 1)
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(update(WebhookDelivery).values(tentativas=MAX_TENTATIVAS - 1))
            await sessao.commit()
        saidas: list[str] = []

        async def cancelar(_: httpx.Request) -> httpx.Response:
            saidas.append("a última")
            raise asyncio.CancelledError

        async def registrar(_: httpx.Request) -> httpx.Response:
            saidas.append("a mais")
            return httpx.Response(204)

        with pytest.raises(asyncio.CancelledError):
            await _rodada(cancelar)
        depois = datetime.now(UTC) + webhook_service.RESERVA_DE_ENTREGA
        monkeypatch.setattr(webhook_service, "_agora", lambda: depois)

        assert await _rodada(registrar) == {"entregues": 0, "pendentes": 0, "falhas": 1}
        assert await _rodada(registrar) == {"entregues": 0, "pendentes": 0, "falhas": 0}

        assert saidas == ["a última"]
        entrega = await _ler(aviso)
        assert (entrega.status, entrega.tentativas) == (StatusWebhook.FALHOU, MAX_TENTATIVAS)
        assert entrega.ultimo_erro == "última tentativa interrompida antes do desfecho"
        itens = (await sessao_db.scalars(select(ItemDLQ))).all()
        assert [i.payload["entrega_id"] for i in itens] == [str(aviso)]


class _Destino:
    """Segura as entregas de um host e conta quantas estão em voo ao mesmo tempo."""

    def __init__(self, preso: str, esperar: int) -> None:
        self._preso = preso
        self._esperar = esperar
        self.em_voo = 0
        self.maximo = 0
        self.recebidos: Counter[str] = Counter()
        self.cheio = asyncio.Event()
        self.liberar = asyncio.Event()

    async def __call__(self, requisicao: httpx.Request) -> httpx.Response:
        self.recebidos[requisicao.url.host] += 1
        if requisicao.url.host == self._preso:
            self.em_voo += 1
            self.maximo = max(self.maximo, self.em_voo)
            if self.em_voo == self._esperar:
                self.cheio.set()
            await self.liberar.wait()
            self.em_voo -= 1
        return httpx.Response(204)


class TestVagas:
    async def test_um_tenant_lento_nao_ocupa_todas_as_vagas(self, cliente, sessao_db) -> None:
        await _enfileirar(cliente, sessao_db, "ocupa", "https://ocupa.exemplo.com/h", 6)
        await _enfileirar(cliente, sessao_db, "outro", "https://outro.exemplo.com/h", 1)
        destino = _Destino("ocupa.exemplo.com", ENTREGAS_SIMULTANEAS)

        presas = [asyncio.create_task(_rodada(destino)) for _ in range(ENTREGAS_SIMULTANEAS)]
        async with asyncio.timeout(60):
            await destino.cheio.wait()
        livre = await _rodada(destino)

        assert livre == {"entregues": 1, "pendentes": 0, "falhas": 0}, "só o aviso do outro"
        assert destino.recebidos["outro.exemplo.com"] == 1
        destino.liberar.set()
        contagens = await asyncio.gather(*presas)
        assert sum(c["entregues"] for c in contagens) == 6
        assert destino.maximo == ENTREGAS_SIMULTANEAS
        assert not webhook_service._em_voo

    async def test_um_destino_de_varios_tenants_tambem_tem_limite(self, cliente, sessao_db) -> None:
        for numero in range(3):
            await _enfileirar(
                cliente, sessao_db, f"mesmo-{numero}", "https://mesmo.exemplo.com/h", 1
            )
        destino = _Destino("mesmo.exemplo.com", ENTREGAS_SIMULTANEAS)
        presas = [
            asyncio.create_task(_rodada(destino, limite=1)) for _ in range(ENTREGAS_SIMULTANEAS)
        ]
        async with asyncio.timeout(60):
            await destino.cheio.wait()

        assert sum((await _rodada(destino)).values()) == 0, "o terceiro aviso espera"
        destino.liberar.set()
        await asyncio.gather(*presas)
        assert (await _rodada(destino))["entregues"] == 1

    @pytest.mark.parametrize("cheio", ["tenant", "destino"])
    async def test_fila_de_quem_esta_no_limite_nao_gasta_a_rodada(
        self, cliente, sessao_db, cheio
    ) -> None:
        """Os avisos de quem está sem vaga são pulados na consulta: com limite de um, a rodada já acha o do outro."""
        [primeiro, *_] = await _enfileirar(
            cliente, sessao_db, "fila", "https://fila.exemplo.com/h", 3
        )
        [livre] = await _enfileirar(cliente, sessao_db, "livre", "https://livre.exemplo.com/h", 1)
        preso = await _ler(primeiro)
        webhook_service._em_voo[preso.tenant_id if cheio == "tenant" else preso.url_destino] = (
            ENTREGAS_SIMULTANEAS
        )
        try:
            assert (await _rodada(_ok, limite=1))["entregues"] == 1
        finally:
            webhook_service._em_voo.clear()

        assert (await _ler(livre)).status == StatusWebhook.ENTREGUE

    async def test_vaga_tomada_durante_a_consulta_deixa_o_aviso_na_fila(
        self, cliente, sessao_db, monkeypatch
    ) -> None:
        [aviso] = await _enfileirar(cliente, sessao_db, "corrida", "https://k.exemplo.com/h", 1)
        original = webhook_service.pendentes_para_entrega
        ocupadas = [uuid.uuid4()]

        async def consulta(sessao, **filtros):
            vencidas = await original(sessao, **filtros)
            for entrega in vencidas:
                ocupadas[0] = entrega.tenant_id
                webhook_service._em_voo[entrega.tenant_id] = ENTREGAS_SIMULTANEAS
            return vencidas

        monkeypatch.setattr(webhook_service, "pendentes_para_entrega", consulta)
        try:
            assert sum((await _rodada(_ok)).values()) == 0
        finally:
            webhook_service._em_voo.clear()

        entrega = await _ler(aviso)
        assert (entrega.status, entrega.tentativas) == (StatusWebhook.PENDENTE, 0)
        monkeypatch.setattr(webhook_service, "pendentes_para_entrega", original)
        assert (await _rodada(_ok))["entregues"] == 1

    async def test_rodada_para_de_pegar_avisos_no_fim_do_tempo_dela(
        self, cliente, sessao_db, monkeypatch
    ) -> None:
        await _enfileirar(cliente, sessao_db, "tempo", "https://tempo.exemplo.com/h", 3)
        agora = [0.0]
        monkeypatch.setattr(webhook_service, "relogio", lambda: agora[0])

        async def demora(_: httpx.Request) -> httpx.Response:
            agora[0] += webhook_service.DURACAO_DA_RODADA_S / 2
            return httpx.Response(204)

        assert (await _rodada(demora))["entregues"] == 2
        assert (await _rodada(demora))["entregues"] == 1


class TestWorker:
    def test_a_rodada_acaba_antes_do_limite_do_job(self) -> None:
        maior_prazo = 60  # `WEBHOOK_TIMEOUT_SECONDS`
        folga = worker_main.WorkerSettings.job_timeout - webhook_service.DURACAO_DA_RODADA_S
        assert folga > 2 * maior_prazo
        assert worker_main.WorkerSettings.max_jobs > worker_main.RODADAS_DE_WEBHOOK

    async def test_rodadas_presas_deixam_vaga_para_os_outros_jobs(self, monkeypatch) -> None:
        liberar = asyncio.Event()
        dentro: list[int] = []

        async def presa(_sessao: object) -> dict[str, int]:
            dentro.append(1)
            await liberar.wait()
            return {"entregues": 1, "pendentes": 0, "falhas": 0}

        monkeypatch.setattr(webhook_service, "processar_pendentes", presa)
        rodadas = [
            asyncio.create_task(worker_main.entregar_webhooks({}))
            for _ in range(worker_main.RODADAS_DE_WEBHOOK)
        ]
        async with asyncio.timeout(60):
            while len(dentro) < worker_main.RODADAS_DE_WEBHOOK:
                await asyncio.sleep(0)

        assert sum((await worker_main.entregar_webhooks({})).values()) == 0
        assert len(dentro) == worker_main.RODADAS_DE_WEBHOOK
        liberar.set()
        await asyncio.gather(*rodadas)
        assert (await worker_main.entregar_webhooks({}))["entregues"] == 1
