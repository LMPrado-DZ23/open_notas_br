"""Webhook `recebido.novo` (célula "webhook de documento recebido" da matriz; V7 E12): rota HTTP real, PostgreSQL
real, transporte SOAP falso com leiaute oficial e entrega HTTP em memória.

O que se prova:

- **um** aviso por documento novo (linha nova na visão por chave), nascido na mesma transação do lote, para a
  NF-e e para o MDF-e (também quando quem busca é o `/v1` do MDF-e);
- **não** avisa de novo: NSU repetido, reprocessamento do mesmo lote, atualização da linha (resumo → completo,
  cancelamento), `consNSU` de documento já gravado, nem um segundo enfileiramento do mesmo fato;
- a mesma chave recebida por outro interessado do tenant é outro documento: outro aviso;
- corpo mínimo (chave, modelo, direção, ambiente, interessado, tipo, ocorrido_em): nada do XML nem do emitente;
- entrega assinada (cabeçalhos padrão e legado conferidos com o segredo do tenant), com retentativa e isolamento
  por tenant; lote que falha não deixa aviso.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from app.api.v2 import recebidos as rota
from app.db.models.distribuicao_dfe import DistribuicaoDfeControle
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.enums import StatusWebhook
from app.db.models.ops import WebhookDelivery
from app.mdfe import dfe_servico
from app.nfe.transporte import ClienteSefaz
from app.webhooks import assinatura, avisos, standard
from app.webhooks import service as webhooks
from sqlalchemy import select, update

from tests.mdfe_consultas_comum import catalogo_mdfe
from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import (
    CNPJ_INTERESSADO,
    chave,
    nota_completa,
    res_nfe,
)
from tests.recebidos_comum import ret_dist as ret_dist_nfe
from tests.recebidos_mdfe_comum import URL_DIST_HOMOLOGACAO as URL_MDFE
from tests.recebidos_mdfe_comum import chave as chave_mdfe
from tests.recebidos_mdfe_comum import mdfe_proc
from tests.recebidos_mdfe_comum import ret_dist as ret_dist_mdfe
from tests.test_recebidos_rotas import endpoints_an

__all__ = ["catalogo_mdfe", "endpoints_an"]

AGORA = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)
DESTINO = "https://erp.example.com/webhook"
CAMPOS = {"chave", "modelo", "direcao", "ambiente", "interessado", "tipo", "ocorrido_em"}


class _Autorizador:
    def __init__(self) -> None:
        self.respostas: list[bytes] = []
        self.pedidos: list[str] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.pedidos.append(url)
        return self.respostas.pop(0)


@pytest.fixture(autouse=True)
def _dns_publico(monkeypatch):
    """Nenhum teste consulta DNS real: o destino resolve para um endereço público."""

    async def publico(host: str) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(webhooks, "resolver_nome", publico)


@pytest.fixture
def an(app_teste):
    autorizador = _Autorizador()
    app_teste.dependency_overrides[rota.obter_transporte] = lambda: autorizador
    app_teste.dependency_overrides[rota.agora] = lambda: AGORA
    app_teste.dependency_overrides[rota.relogio_da_resposta] = lambda: lambda: AGORA
    yield autorizador
    app_teste.dependency_overrides.pop(rota.obter_transporte, None)
    app_teste.dependency_overrides.pop(rota.agora, None)


async def _com_webhook(cliente, cabecalho) -> str:
    resposta = await cliente.post("/v1/me/webhook", json={"url": DESTINO}, headers=cabecalho)
    assert resposta.status_code == 200, resposta.text
    return resposta.json()["segredo"]


async def _avisos(sessao_db) -> list[WebhookDelivery]:
    sessao_db.expire_all()
    return list(
        (
            await sessao_db.scalars(
                select(WebhookDelivery)
                .where(WebhookDelivery.tipo_evento == "recebido.novo")
                .order_by(WebhookDelivery.created_at, WebhookDelivery.chave_evento)
            )
        ).all()
    )


async def _sincronizar(cliente, cabecalho, **corpo):
    resposta = await cliente.post("/v2/recebidos/sincronizar", json=corpo, headers=cabecalho)
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def _tenant_id(dados) -> uuid.UUID:
    return uuid.UUID(dados["tenant"]["id"])


class TestUmAvisoPorDocumentoNovo:
    async def test_nfe_novas_avisam_uma_vez_e_atualizacao_ou_repeticao_nao(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _com_webhook(cliente, cab)
        chave_nfe, proc = nota_completa()
        lote = ret_dist_nfe(
            "138", ult=2, maximo=9, docs=((1, res_nfe(chave_nfe)), (2, res_nfe(chave(2))))
        )
        an.respostas.append(lote)
        await _sincronizar(cliente, cab)

        enviados = await _avisos(sessao_db)
        assert [aviso.payload["chave"] for aviso in enviados] == sorted([chave_nfe, chave(2)])
        aviso = next(item for item in enviados if item.payload["chave"] == chave_nfe)
        assert set(aviso.payload) == CAMPOS, "corpo mínimo: nada do XML nem do emitente"
        assert {campo: aviso.payload[campo] for campo in CAMPOS - {"ocorrido_em"}} == {
            "chave": chave_nfe,
            "modelo": "nfe",
            "direcao": "recebido",
            "ambiente": "homologacao",
            "interessado": CNPJ_INTERESSADO,
            "tipo": "resumo",
        }
        assert aviso.chave_evento == (
            f"recebido:nfe-homologacao-{CNPJ_INTERESSADO}-{chave_nfe}:recebido.novo:novo"
        )
        assert aviso.tenant_id == await _tenant_id(tenant_pronto)
        assert (aviso.status, aviso.url_destino) == (StatusWebhook.PENDENTE, DESTINO)

        # Reprocessar o mesmo lote (controle voltado à mão), completar o resumo e repetir um NSU por consNSU.
        await sessao_db.execute(update(DistribuicaoDfeControle).values(ultimo_nsu="0" * 15))
        await sessao_db.commit()
        an.respostas.append(lote)
        repetido = await _sincronizar(cliente, cab)
        assert (repetido["nsus_repetidos"], repetido["documentos_novos"]) == (2, 0)
        an.respostas.append(ret_dist_nfe("138", ult=3, maximo=9, docs=((3, proc),)))
        completo = await _sincronizar(cliente, cab)
        assert completo["documentos_atualizados"] == 1
        an.respostas.append(ret_dist_nfe("138", ult=0, maximo=0, docs=((1, res_nfe(chave_nfe)),)))
        await _sincronizar(cliente, cab, nsu="1")

        assert len(await _avisos(sessao_db)) == 2, "nenhum aviso além dos dois documentos novos"

    async def test_mdfe_novo_avisa_e_o_cancelamento_nao(
        self, cliente, sessao_db, tenant_pronto, catalogo_mdfe, an
    ) -> None:
        from tests.recebidos_mdfe_comum import proc_evento

        cab = tenant_pronto["cabecalho"]
        await _com_webhook(cliente, cab)
        c1, xml = mdfe_proc(1)
        an.respostas.append(
            ret_dist_mdfe("138", ult=2, maximo=2, docs=((1, xml), (2, proc_evento(c1))))
        )
        corpo = await _sincronizar(cliente, cab, modelo="mdfe")
        assert (corpo["documentos_novos"], corpo["documentos_atualizados"]) == (1, 1)

        [aviso] = await _avisos(sessao_db)
        assert (aviso.payload["modelo"], aviso.payload["chave"], aviso.payload["tipo"]) == (
            "mdfe",
            c1,
            "completo",
        )
        assert aviso.chave_evento.startswith("recebido:mdfe-homologacao-")

    async def test_mdfe_buscado_pelo_v1_avisa_e_o_v2_nao_repete(
        self, cliente, sessao_db, tenant_pronto, catalogo_mdfe, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _com_webhook(cliente, cab)
        tenant_id = await _tenant_id(tenant_pronto)

        class _V1:
            async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
                assert url == URL_MDFE
                return ret_dist_mdfe("138", ult=1, maximo=3, docs=((1, mdfe_proc(1)[1]),))

        await dfe_servico.consultar(
            sessao_db,
            tenant_id=tenant_id,
            cnpj=CNPJ_INTERESSADO,
            ambiente="2",
            url=URL_MDFE,
            cliente=ClienteSefaz(_V1()),
            agora=AGORA,
        )
        await sessao_db.commit()
        assert [aviso.payload["chave"] for aviso in await _avisos(sessao_db)] == [chave_mdfe(1)]

        # O /v2 continua do NSU 1 e, mesmo recebendo de novo o NSU 1 por consNSU, não avisa de novo.
        an.respostas.append(ret_dist_mdfe("138", ult=0, maximo=0, docs=((1, mdfe_proc(1)[1]),)))
        await _sincronizar(cliente, cab, modelo="mdfe", nsu="1")
        an.respostas.append(ret_dist_mdfe("138", ult=2, maximo=3, docs=((2, mdfe_proc(2)[1]),)))
        await _sincronizar(cliente, cab, modelo="mdfe")
        assert [aviso.payload["chave"] for aviso in await _avisos(sessao_db)] == [
            chave_mdfe(1),
            chave_mdfe(2),
        ]

    async def test_mesma_chave_para_outro_interessado_e_outro_documento(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _com_webhook(cliente, cab)
        filial = "11222333000262"
        for interessado in (CNPJ_INTERESSADO, filial):
            an.respostas.append(
                ret_dist_nfe("138", ult=1, maximo=9, docs=((1, res_nfe(chave(1))),))
            )
            await _sincronizar(cliente, cab, interessado=interessado)
        enviados = await _avisos(sessao_db)
        assert sorted(aviso.payload["interessado"] for aviso in enviados) == [
            CNPJ_INTERESSADO,
            filial,
        ]
        assert len({aviso.chave_evento for aviso in enviados}) == 2

    async def test_segundo_enfileiramento_do_mesmo_documento_nao_duplica(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _com_webhook(cliente, cab)
        an.respostas.append(ret_dist_nfe("138", ult=1, maximo=9, docs=((1, res_nfe(chave(1))),)))
        await _sincronizar(cliente, cab)
        tenant_id = await _tenant_id(tenant_pronto)
        linhas = list((await sessao_db.scalars(select(DocumentoRecebido))).all())
        assert await avisos.avisar_recebidos_novos(sessao_db, tenant_id, linhas) == 1
        await sessao_db.commit()
        assert len(await _avisos(sessao_db)) == 1, "a chave do fato barra a segunda entrega"
        assert await avisos.avisar_recebidos_novos(sessao_db, tenant_id, []) == 0

    async def test_sem_webhook_configurado_grava_o_documento_e_nao_avisa(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an
    ) -> None:
        an.respostas.append(ret_dist_nfe("138", ult=1, maximo=9, docs=((1, res_nfe(chave(1))),)))
        corpo = await _sincronizar(cliente, tenant_pronto["cabecalho"])
        assert corpo["documentos_novos"] == 1
        assert await _avisos(sessao_db) == []


class TestEntrega:
    async def test_entrega_assinada_e_retentativa(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        segredo = await _com_webhook(cliente, cab)
        an.respostas.append(ret_dist_nfe("138", ult=1, maximo=9, docs=((1, res_nfe(chave(1))),)))
        await _sincronizar(cliente, cab)

        recebidos: list[httpx.Request] = []
        codigos = [500, 200]

        def receptor(requisicao: httpx.Request) -> httpx.Response:
            recebidos.append(requisicao)
            return httpx.Response(codigos.pop(0))

        async with httpx.AsyncClient(transport=httpx.MockTransport(receptor)) as http:
            primeira = await webhooks.processar_pendentes(sessao_db, cliente=http)
            await sessao_db.commit()
            assert primeira == {"entregues": 0, "pendentes": 1, "falhas": 0}
            [aviso] = await _avisos(sessao_db)
            assert (aviso.status, aviso.tentativas) == (StatusWebhook.PENDENTE, 1)
            assert aviso.proxima_tentativa is not None, "500 é transitório: volta para a fila"

            await sessao_db.execute(
                update(WebhookDelivery)
                .where(WebhookDelivery.id == aviso.id)
                .values(proxima_tentativa=datetime.now(UTC))
            )
            await sessao_db.commit()
            segunda = await webhooks.processar_pendentes(sessao_db, cliente=http)
            await sessao_db.commit()
        assert segunda["entregues"] == 1

        requisicao = recebidos[-1]
        assert requisicao.url == DESTINO
        corpo = requisicao.content
        assert json.loads(corpo)["chave"] == chave(1) and set(json.loads(corpo)) == CAMPOS
        assert requisicao.headers["webhook-event"] == "recebido.novo"
        assert (
            recebidos[0].headers["webhook-id"] == requisicao.headers["webhook-id"] == str(aviso.id)
        ), "a retentativa é a mesma entrega"
        standard.verificar(
            standard.de_bytes(segredo.encode("utf-8")),
            corpo,
            entrega_id=requisicao.headers["webhook-id"],
            timestamp=requisicao.headers["webhook-timestamp"],
            assinatura=requisicao.headers["webhook-signature"],
        )
        assinatura.verificar(
            segredo.encode("utf-8"), corpo, requisicao.headers[assinatura.CABECALHO_ASSINATURA]
        )
        [entregue] = await _avisos(sessao_db)
        assert entregue.status == StatusWebhook.ENTREGUE

    async def test_aviso_fica_no_tenant_que_recebeu(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an
    ) -> None:
        await _com_webhook(cliente, tenant_pronto["cabecalho"])
        outro = await tenant_com_escopo(cliente)
        await _com_webhook(cliente, outro["cabecalho"])
        an.respostas.append(ret_dist_nfe("138", ult=1, maximo=9, docs=((1, res_nfe(chave(1))),)))
        await _sincronizar(cliente, tenant_pronto["cabecalho"])
        [aviso] = await _avisos(sessao_db)
        assert aviso.tenant_id == await _tenant_id(tenant_pronto)
        assert aviso.tenant_id != uuid.UUID(outro["tenant"]["id"])
        reprocessar = await cliente.post(
            f"/v2/webhooks/entregas/{aviso.id}/reprocessar", headers=outro["cabecalho"]
        )
        assert reprocessar.status_code == 404, "a entrega de A não existe para B"

    async def test_lote_que_falha_nao_deixa_aviso(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _com_webhook(cliente, cab)
        an.respostas.append(
            ret_dist_nfe(
                "138", ult=2, maximo=2, docs=((1, res_nfe(chave(1))), (5, res_nfe(chave(5))))
            )
        )
        falha = await cliente.post("/v2/recebidos/sincronizar", json={}, headers=cab)
        assert falha.status_code == 422 and falha.json()["codigo"] == "LOTE_DFE_INCONSISTENTE"
        assert await _avisos(sessao_db) == []

    async def test_falha_depois_do_aviso_enfileirado_desfaz_o_aviso(
        self, cliente, sessao_db, tenant_pronto, endpoints_an, an, monkeypatch
    ) -> None:
        """O aviso já está na sessão (enfileirado de verdade) quando o lote cai: nada fica."""
        from app.recebidos import distribuicao

        cab = tenant_pronto["cabecalho"]
        await _com_webhook(cliente, cab)
        enfileirados: list[int] = []

        async def avisar_e_cair(sessao, tenant_id, linhas):
            enfileirados.append(await avisos.avisar_recebidos_novos(sessao, tenant_id, linhas))
            raise RuntimeError("queda do banco depois do aviso")

        monkeypatch.setattr(distribuicao, "avisar_recebidos_novos", avisar_e_cair)
        an.respostas.append(ret_dist_nfe("138", ult=1, maximo=9, docs=((1, res_nfe(chave(1))),)))
        with pytest.raises(RuntimeError, match="depois do aviso"):
            await cliente.post("/v2/recebidos/sincronizar", json={}, headers=cab)
        assert enfileirados == [1], "o aviso chegou a ser enfileirado"
        assert await _avisos(sessao_db) == []
        assert list((await sessao_db.scalars(select(DocumentoRecebido))).all()) == []
