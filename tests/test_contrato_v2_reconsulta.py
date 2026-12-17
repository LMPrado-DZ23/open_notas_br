"""ONB-040 e ONB-031: reconsulta de evento incerto e prova incompleta completada pela consulta de situação.

Nenhum teste fala com autoridade real: o transporte é o dublê do `conftest` (`transporte_falso`) e as respostas
são sintéticas no leiaute oficial (`retConsSitNFe` 4.00 com `procEventoNFe`), validadas no XSD pelo serviço.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.contrato_v2 import reconsulta
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.ops import WebhookDelivery
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree
from sqlalchemy import select, update

from tests.contrato_v2_comum import (
    NS,
    NS_DSIG,
    cabecalho,
    evento_enviado,
    pedido,
    prot_nfe,
    referencia,
    resposta_homologacao,
    ret_evento,
    situacao,
)
from tests.nfe_comum import autorizar_enviado, retorno_evento

JUSTIFICATIVA = "Cancelamento por erro de digitacao no pedido"


@pytest.fixture(autouse=True)
def _rede_sem_trava_estrita(rede_sem_trava):
    """A consulta só lê: nada fica travado enquanto a autoridade não responde (vigia sempre no modo estrito)."""
    yield
    assert rede_sem_trava.avisos == {}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


async def _consulta_cadastrada(sessao_db) -> None:
    sessao_db.add(
        WebserviceSefaz(
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
            url="https://homologacao.sefaz.invalida/nfe/consulta",
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao_db.commit()


async def _emitido(cliente, tenant, transporte_falso, impl=None) -> tuple[dict, dict]:
    async def autorizar(*, url, corpo, timeout_s):
        return resposta_homologacao(corpo)

    transporte_falso["impl"] = impl or autorizar
    corpo = pedido(ambiente="homologacao")
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )
    assert resposta.status_code == 201, resposta.text
    return corpo, resposta.json()


async def _digest(sessao_db, chave: str) -> str:
    xml = await sessao_db.scalar(
        select(FiscalDocument.xml_assinado).where(FiscalDocument.chave == chave)
    )
    return etree.fromstring(xml.encode()).findtext(f".//{{{NS_DSIG}}}DigestValue")


def _proibido():
    async def nao_chame(*, url, corpo, timeout_s):
        raise AssertionError("a autoridade não devia ser consultada")

    return nao_chame


async def _evento_incerto(cliente, tenant, transporte_falso, ref: str) -> tuple[dict, str]:
    """Cancelamento que saiu e ficou sem resposta: devolve o pedido e o `evento` assinado que saiu."""
    enviado: dict[str, str] = {}

    async def cai(*, url, corpo, timeout_s):
        enviado["evento"] = evento_enviado(corpo)
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    corpo = {
        "tipo": "cancelamento",
        "idempotencia": referencia(),
        "dados": {"justificativa": JUSTIFICATIVA},
    }
    resposta = await cliente.post(
        f"/v2/nfe/documentos/{ref}/eventos", json=corpo, headers=tenant["cabecalho"]
    )
    assert resposta.status_code == 504, resposta.text
    return corpo, enviado["evento"]


def _responder(transporte_falso, conteudo: bytes) -> None:
    async def responde(*, url, corpo, timeout_s):
        assert b"consSitNFe" in corpo
        return conteudo

    transporte_falso["impl"] = responde


async def _envelhecer(sessao_db, idempotencia: str) -> None:
    await sessao_db.execute(
        update(EventoV2)
        .where(EventoV2.idempotencia == idempotencia)
        .values(created_at=datetime.now(UTC) - timedelta(minutes=11))
    )
    await sessao_db.commit()


# ------------------------------------------------------------------ evento incerto (ONB-040)


async def test_evento_incerto_com_prova_na_consulta_vira_registrado_e_cancela(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    await _consulta_cadastrada(sessao_db)
    cab = tenant_pronto["cabecalho"]
    await cliente.post(
        "/v1/me/webhook", json={"url": "https://erp.example.com/webhook"}, headers=cab
    )
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    pedido_evento, evento_xml = await _evento_incerto(cliente, tenant_pronto, transporte_falso, ref)
    digest = await _digest(sessao_db, chave)
    _responder(
        transporte_falso,
        situacao(
            chave,
            cstat="101",
            protocolo=prot_nfe(chave, digest),
            eventos=(evento_xml + ret_evento(chave, nprot="135260000000077"),),
        ),
    )
    rota = f"/v2/nfe/documentos/{ref}/eventos/{pedido_evento['idempotencia']}/reconsultar"

    resolvido = await cliente.post(rota, headers=cab)

    assert resolvido.status_code == 200, resolvido.text
    corpo_evento = resolvido.json()
    assert corpo_evento["estado"] == "registrado" and corpo_evento["sequencia"] == 1
    assert corpo_evento["prova_evento"]["nProt"] == "135260000000077"
    assert corpo_evento["prova_evento"]["cStat"] == "135"
    documento = (await cliente.get(f"/v2/nfe/documentos/{ref}", headers=cab)).json()
    assert documento["estado"] == "cancelado"
    xml = await cliente.get(f"/v2/nfe/documentos/{ref}/eventos/cancelamento/1/xml", headers=cab)
    assert xml.status_code == 200 and b"135260000000077" in xml.content
