"""ONB-040 e ONB-031: reconsulta de evento incerto e prova incompleta completada pela consulta de situação.

Nenhum teste fala com autoridade real: o transporte é o dublê do `conftest` (`transporte_falso`) e as respostas
são sintéticas no leiaute oficial (`retConsSitNFe` 4.00 com `procEventoNFe`), validadas no XSD pelo serviço.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest
from app.contrato_v2 import reconsulta
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.ops import WebhookDelivery
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree
from sqlalchemy import delete, select, update

from tests.contrato_v2_comum import (
    NS,
    NS_DSIG,
    cabecalho,
    envelhecer_envios,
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
        .values(created_at=EventoV2.created_at - timedelta(minutes=11))
    )
    await envelhecer_envios(sessao_db)
    await sessao_db.commit()


# ------------------------------------------------------------------ evento incerto (ONB-040)


@pytest.mark.parametrize("de_outro_sistema", [False, True])
async def test_evento_incerto_com_prova_na_consulta_vira_registrado_e_cancela(
    cliente, tenant_pronto, transporte_falso, sessao_db, de_outro_sistema
):
    """O cancelamento é um só por nota: o registrado por outro sistema, com outra justificativa, também resolve o pedido."""
    await _consulta_cadastrada(sessao_db)
    cab = tenant_pronto["cabecalho"]
    await cliente.post(
        "/v1/me/webhook", json={"url": "https://erp.example.com/webhook"}, headers=cab
    )
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    pedido_evento, evento_xml = await _evento_incerto(cliente, tenant_pronto, transporte_falso, ref)
    if de_outro_sistema:
        evento_xml = re.sub(
            "<xJust>.*</xJust>", "<xJust>Cancelada pelo outro sistema</xJust>", evento_xml
        )
        assert "outro sistema" in evento_xml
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
    avisos = (
        await sessao_db.scalars(select(WebhookDelivery).order_by(WebhookDelivery.created_at))
    ).all()
    assert [a.tipo_evento for a in avisos][-2:] == [
        "evento.registrado",
        "documento.estado_alterado",
    ]

    # Idempotente: com o veredito gravado, a reconsulta não vai mais à autoridade.
    transporte_falso["impl"] = _proibido()
    de_novo = await cliente.post(rota, headers=cab)
    assert de_novo.json()["estado"] == "registrado" and de_novo.json()["ja_existia"] is True
    gravados = (
        await sessao_db.scalars(select(NfeEvento).where(NfeEvento.tipo_evento == "110111"))
    ).all()
    assert len(gravados) == 1


async def test_evento_listado_sem_protocolo_nao_vira_registrado(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    """Nunca `registrado` sem prova: o `retEvento` sem `nProt` deixa o evento incerto."""
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    pedido_evento, evento_xml = await _evento_incerto(cliente, tenant_pronto, transporte_falso, ref)
    digest = await _digest(sessao_db, chave)
    _responder(
        transporte_falso,
        situacao(
            chave,
            protocolo=prot_nfe(chave, digest),
            eventos=(evento_xml + ret_evento(chave, nprot=None),),
        ),
    )
    cab = tenant_pronto["cabecalho"]
    rota = f"/v2/nfe/documentos/{ref}/eventos/{pedido_evento['idempotencia']}/reconsultar"
    await _envelhecer(sessao_db, pedido_evento["idempotencia"])

    resposta = (await cliente.post(rota, headers=cab)).json()

    assert resposta["estado"] == "situacao_incerta" and resposta["prova_evento"]["nProt"] is None
    assert (await cliente.get(f"/v2/nfe/documentos/{ref}", headers=cab)).json()["estado"] == (
        "cancelamento_pendente"
    )


async def test_evento_que_o_autorizador_nao_tem_volta_a_poder_ser_tentado(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    pedido_evento, _ = await _evento_incerto(cliente, tenant_pronto, transporte_falso, ref)
    digest = await _digest(sessao_db, chave)
    cab = tenant_pronto["cabecalho"]
    rota = f"/v2/nfe/documentos/{ref}/eventos/{pedido_evento['idempotencia']}/reconsultar"
    sem_evento = situacao(chave, protocolo=prot_nfe(chave, digest))

    # Transmissão recém-feita: a ausência na lista ainda não prova nada.
    _responder(transporte_falso, sem_evento)
    assert (await cliente.post(rota, headers=cab)).json()["estado"] == "situacao_incerta"

    await _envelhecer(sessao_db, pedido_evento["idempotencia"])
    _responder(transporte_falso, sem_evento)
    veredito = (await cliente.post(rota, headers=cab)).json()
    assert veredito["estado"] == "nao_registrado"

    # A mesma idempotência transmite de novo, agora com registro.
    async def registra(*, url, corpo, timeout_s):
        return retorno_evento(chave=chave, protocolo="135260000000088")

    transporte_falso["impl"] = registra
    repetido = await cliente.post(
        f"/v2/nfe/documentos/{ref}/eventos", json=pedido_evento, headers=cab
    )
    assert repetido.status_code == 201, repetido.text
    assert repetido.json()["estado"] == "registrado"
    assert (await cliente.get(f"/v2/nfe/documentos/{ref}", headers=cab)).json()["estado"] == (
        "cancelado"
    )
    # Corpo diferente com a mesma idempotência continua sendo conflito.
    outro = {**pedido_evento, "dados": {"justificativa": JUSTIFICATIVA + " de novo"}}
    conflito = await cliente.post(f"/v2/nfe/documentos/{ref}/eventos", json=outro, headers=cab)
    assert conflito.status_code == 409


async def test_nfe_desconhecida_na_consulta_nao_conclui_nada(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref = corpo["referencia"]
    pedido_evento, _ = await _evento_incerto(cliente, tenant_pronto, transporte_falso, ref)
    await _envelhecer(sessao_db, pedido_evento["idempotencia"])
    _responder(transporte_falso, situacao(doc["chave"], cstat="217"))
    rota = f"/v2/nfe/documentos/{ref}/eventos/{pedido_evento['idempotencia']}/reconsultar"

    resposta = await cliente.post(rota, headers=tenant_pronto["cabecalho"])

    assert resposta.json()["estado"] == "situacao_incerta"


async def test_evento_de_outra_sequencia_ja_gravada_nao_e_confundido(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    """Só conta evento que este serviço ainda não tem gravado: a CC-e 1 já registrada não resolve a 2."""
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    cab = tenant_pronto["cabecalho"]

    async def registra(*, url, corpo, timeout_s):
        return retorno_evento(chave=chave, tipo="110110", protocolo="135260000000011")

    transporte_falso["impl"] = registra
    carta = {"correcao": "Corrigir o endereco de entrega para Rua B, 200"}
    primeira = await cliente.post(
        f"/v2/nfe/documentos/{ref}/eventos",
        json={"tipo": "carta_correcao", "idempotencia": referencia(), "dados": carta},
        headers=cab,
    )
    assert primeira.json()["estado"] == "registrado"
    gravada = await sessao_db.scalar(select(NfeEvento).where(NfeEvento.tipo_evento == "110110"))
    # O XML gravado tem a declaração; dentro do `procEventoNFe` da consulta ele vem sem ela.
    primeira_xml = etree.tostring(etree.fromstring(gravada.xml_evento.encode()), encoding="unicode")
    enviados: dict[str, str] = {}

    async def cai(*, url, corpo, timeout_s):
        enviados["evento"] = evento_enviado(corpo)
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    segunda = {"tipo": "carta_correcao", "idempotencia": referencia(), "dados": carta}
    assert (
        await cliente.post(f"/v2/nfe/documentos/{ref}/eventos", json=segunda, headers=cab)
    ).status_code == 504
    digest = await _digest(sessao_db, chave)
    # A consulta lista só a sequência 1 (já nossa): a 2 não está lá.
    _responder(
        transporte_falso,
        situacao(
            chave,
            protocolo=prot_nfe(chave, digest),
            eventos=(
                primeira_xml
                + ret_evento(chave, tipo="110110", sequencia=1, nprot="135260000000011"),
            ),
        ),
    )
    rota = f"/v2/nfe/documentos/{ref}/eventos/{segunda['idempotencia']}/reconsultar"
    so_a_primeira = await cliente.post(rota, headers=cab)
    assert so_a_primeira.status_code == 200, so_a_primeira.text
    assert so_a_primeira.json()["estado"] == "situacao_incerta"

    _responder(
        transporte_falso,
        situacao(
            chave,
            protocolo=prot_nfe(chave, digest),
            eventos=(
                primeira_xml
                + ret_evento(chave, tipo="110110", sequencia=1, nprot="135260000000011"),
                enviados["evento"]
                + ret_evento(chave, tipo="110110", sequencia=2, nprot="135260000000012"),
            ),
        ),
    )
    resolvida = (await cliente.post(rota, headers=cab)).json()
    assert resolvida["estado"] == "registrado" and resolvida["sequencia"] == 2
    # Carta de correção não muda o estado do documento.
    assert (await cliente.get(f"/v2/nfe/documentos/{ref}", headers=cab)).json()["estado"] == (
        "autorizado"
    )


async def test_reconsulta_de_evento_sem_resposta_e_504_e_nada_muda(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    await _consulta_cadastrada(sessao_db)
    corpo, _ = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref = corpo["referencia"]
    pedido_evento, _ = await _evento_incerto(cliente, tenant_pronto, transporte_falso, ref)
    rota = f"/v2/nfe/documentos/{ref}/eventos/{pedido_evento['idempotencia']}/reconsultar"

    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    resposta = await cliente.post(rota, headers=tenant_pronto["cabecalho"])

    assert resposta.status_code == 504
    assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert resposta.json()["pode_ter_sido_processada"] is True


async def test_resposta_sobre_outra_chave_e_recusada_sem_gravar(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref = corpo["referencia"]
    pedido_evento, _ = await _evento_incerto(cliente, tenant_pronto, transporte_falso, ref)
    outra = doc["chave"][:-1] + ("0" if doc["chave"][-1] != "0" else "1")
    _responder(transporte_falso, situacao(outra, cstat="217"))
    rota = f"/v2/nfe/documentos/{ref}/eventos/{pedido_evento['idempotencia']}/reconsultar"

    resposta = await cliente.post(rota, headers=tenant_pronto["cabecalho"])

    assert resposta.status_code == 504 and resposta.json()["pode_ter_sido_processada"] is True
    evento = await sessao_db.scalar(
        select(EventoV2).where(EventoV2.idempotencia == pedido_evento["idempotencia"])
    )
    assert evento.estado == "situacao_incerta"


async def test_reconsulta_de_evento_inexistente_e_404(cliente, tenant_pronto, transporte_falso):
    corpo, _ = await _emitido(cliente, tenant_pronto, transporte_falso)
    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos/{referencia()}/reconsultar",
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 404
    assert resposta.json()["codigo"] == "EVENTO_NAO_ENCONTRADO"


def test_evento_de_outra_chave_na_consulta_nao_prova():
    chave = "52261211222333000181550010000000011000000011"
    outra = "52261211222333000181550010000000021000000021"
    evento = (
        f'<evento xmlns="{NS}" versao="1.00"><infEvento Id="ID1101115226">'
        f"<tpAmb>2</tpAmb><chNFe>{outra}</chNFe><tpEvento>110111</tpEvento><nSeqEvento>1</nSeqEvento>"
        "</infEvento></evento>"
    )
    raiz = etree.fromstring(
        f'<retConsSitNFe xmlns="{NS}"><procEventoNFe versao="1.00">{evento}'
        f"{ret_evento(outra, nprot='135260000000001')}</procEventoNFe></retConsSitNFe>".encode()
    )
    [alheio] = reconsulta._eventos(raiz, chave=chave, tp_amb="2")
    assert (alheio.confere, alheio.com_prova) == (False, False)
    [proprio] = reconsulta._eventos(raiz, chave=outra, tp_amb="2")
    assert proprio.com_prova is True


# ------------------------------------------------------------------ prova incompleta já com protocolo (ONB-031)


async def _incerto_com_protocolo(cliente, tenant_pronto, transporte_falso) -> tuple[dict, dict]:
    """`protNFe` com 100 mas sem `tpAmb`/`dhRecbto`: protocolo gravado, prova incompleta."""
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso, impl=autorizar_enviado)
    assert doc["estado"] == "situacao_incerta" and doc["prova"]["nProt"] == "135260000000001"
    return corpo, doc


async def test_reconsulta_completa_a_prova_incompleta(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _incerto_com_protocolo(cliente, tenant_pronto, transporte_falso)
    chave = doc["chave"]
    _responder(
        transporte_falso,
        situacao(
            chave,
            protocolo=prot_nfe(chave, await _digest(sessao_db, chave), nprot="152260000000003"),
        ),
    )

    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar", headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    resolvido = resposta.json()
    assert resolvido["estado"] == "autorizado"
    assert resolvido["prova"]["nProt"] == "152260000000003"
    assert resolvido["prova"]["tpAmb"] == "2" and resolvido["prova"]["dhRecbto"]
    xml = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/xml", headers=tenant_pronto["cabecalho"]
    )
    assert xml.status_code == 200 and b"152260000000003" in xml.content


async def test_envio_com_prova_incompleta_avisa_uma_vez(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    """O retorno do envio traz protocolo com prova incompleta: a gravação da prova já leva o registro a `situacao_incerta`
    com aviso, e o fim da emissão não avisa de novo."""
    from tests.contingencia_v2_comum import avisos, com_webhook

    await com_webhook(cliente, tenant_pronto)
    corpo, _doc = await _incerto_com_protocolo(cliente, tenant_pronto, transporte_falso)
    assert await avisos(sessao_db, corpo["referencia"]) == [
        ("documento.estado_alterado", "situacao_incerta")
    ]


@pytest.mark.parametrize("estado", ["situacao_incerta", "erro_envio"])
async def test_prova_completada_avisa_uma_vez(
    estado, cliente, tenant_pronto, transporte_falso, sessao_db
):
    """A prova completada leva o registro junto (`registro_acompanha_prova`), com um aviso só: o fim da reconsulta não
    repete o aviso que a gravação da prova já deu."""
    from tests.contingencia_v2_comum import avisos, com_webhook

    await _consulta_cadastrada(sessao_db)
    await com_webhook(cliente, tenant_pronto)
    corpo, doc = await _incerto_com_protocolo(cliente, tenant_pronto, transporte_falso)
    await sessao_db.execute(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == corpo["referencia"])
        .values(estado=estado)
    )
    await sessao_db.commit()
    chave = doc["chave"]
    _responder(
        transporte_falso,
        situacao(
            chave,
            protocolo=prot_nfe(chave, await _digest(sessao_db, chave), nprot="152260000000003"),
        ),
    )
    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.json()["estado"] == "autorizado", resposta.text
    assert [e for _tipo, e in await avisos(sessao_db, corpo["referencia"])][-1:] == ["autorizado"]
    assert [e for _tipo, e in await avisos(sessao_db, corpo["referencia"])].count("autorizado") == 1


@pytest.mark.parametrize(
    "resposta_consulta",
    [
        pytest.param(lambda chave, digest: situacao(chave, cstat="217"), id="nao_consta"),
        pytest.param(
            lambda chave, digest: situacao(
                chave, protocolo=prot_nfe(chave, digest, completo=False)
            ),
            id="protocolo_de_outro_ambiente",
        ),
        pytest.param(
            lambda chave, digest: situacao(chave, protocolo=prot_nfe(chave, digest, nprot="")),
            id="protocolo_sem_nprot",
        ),
    ],
)
async def test_resposta_sem_prova_completa_nao_mexe_na_prova_gravada(
    cliente, tenant_pronto, transporte_falso, sessao_db, resposta_consulta
):
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _incerto_com_protocolo(cliente, tenant_pronto, transporte_falso)
    chave = doc["chave"]
    antes = await sessao_db.scalar(
        select(FiscalDocument.xml_autorizado).where(FiscalDocument.chave == chave)
    )
    _responder(transporte_falso, resposta_consulta(chave, await _digest(sessao_db, chave)))

    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar", headers=tenant_pronto["cabecalho"]
    )

    assert resposta.json()["estado"] == "situacao_incerta"
    assert resposta.json()["prova"]["nProt"] == "135260000000001"
    sessao_db.expire_all()
    depois = await sessao_db.scalar(
        select(FiscalDocument.xml_autorizado).where(FiscalDocument.chave == chave)
    )
    assert depois == antes


async def test_prova_completa_gravada_nunca_e_sobrescrita(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    """Outro lado: com a prova já completa, a reconsulta não pergunta nada e não troca o XML."""
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    await sessao_db.execute(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == corpo["referencia"])
        .values(estado="situacao_incerta")
    )
    await sessao_db.commit()
    antes = await sessao_db.scalar(
        select(FiscalDocument.xml_autorizado).where(FiscalDocument.chave == doc["chave"])
    )
    transporte_falso["impl"] = _proibido()

    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar", headers=tenant_pronto["cabecalho"]
    )

    assert resposta.json()["estado"] == "autorizado"
    sessao_db.expire_all()
    depois = await sessao_db.scalar(
        select(FiscalDocument.xml_autorizado).where(FiscalDocument.chave == doc["chave"])
    )
    assert depois == antes


# ------------------------------------------------------------------ achado P1 da revisão do PR #182


class _Queda(RuntimeError):
    """O processo cai depois de `registrar` commitar o `NfeEvento` e antes do vínculo com o `EventoV2`."""


async def _evento_com_queda_depois_do_registro(
    cliente, tenant_pronto, transporte_falso, monkeypatch, ref, chave, *, tipo, dados, cstat="135"
) -> dict:
    from app.api.v2 import documentos

    real = documentos.evento_servico.registrar

    async def registra_e_cai(*args, **kwargs):
        await real(*args, **kwargs)
        raise _Queda("queda entre os dois commits")

    async def autoridade(*, url, corpo, timeout_s):
        codigo = "110111" if tipo == "cancelamento" else "110110"
        # A sequência é a do pedido, como o autorizador a devolve no `retEvento`.
        sequencia = re.search(rb"<nSeqEvento>(\d+)</nSeqEvento>", corpo)
        return retorno_evento(
            chave=chave,
            tipo=codigo,
            cstat=cstat,
            protocolo="135260000000055",
            sequencia=int(sequencia[1]) if sequencia else 1,
            registrado_em=datetime.now(UTC).isoformat(timespec="seconds"),
        )

    transporte_falso["impl"] = autoridade
    monkeypatch.setattr(documentos.evento_servico, "registrar", registra_e_cai)
    corpo = {"tipo": tipo, "idempotencia": referencia(), "dados": dados}
    # A queda chega ao teste como exceção (às vezes embrulhada pelo grupo de tarefas do servidor) ou já como o 500 que
    # o processo de pé responderia.
    caiu = False

    async def chamar() -> None:
        nonlocal caiu
        try:
            resposta = await cliente.post(
                f"/v2/nfe/documentos/{ref}/eventos", json=corpo, headers=tenant_pronto["cabecalho"]
            )
        except* _Queda:
            caiu = True
        else:
            caiu = resposta.status_code == 500

    try:
        await chamar()
    except _Queda:
        caiu = True
    assert caiu
    monkeypatch.setattr(documentos.evento_servico, "registrar", real)
    return corpo


async def test_queda_entre_registro_local_e_vinculo_recupera_o_registro_orfao(
    cliente, tenant_pronto, transporte_falso, sessao_db, monkeypatch
):
    """Codex P1: com o `NfeEvento` local órfão, a reconsulta liga o registro em vez de concluir ausência."""
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    pedido_evento = await _evento_com_queda_depois_do_registro(
        cliente,
        tenant_pronto,
        transporte_falso,
        monkeypatch,
        ref,
        chave,
        tipo="cancelamento",
        dados={"justificativa": JUSTIFICATIVA},
    )
    await _envelhecer(sessao_db, pedido_evento["idempotencia"])
    transporte_falso["impl"] = _proibido()
    cab = tenant_pronto["cabecalho"]

    resolvido = await cliente.post(
        f"/v2/nfe/documentos/{ref}/eventos/{pedido_evento['idempotencia']}/reconsultar", headers=cab
    )

    assert resolvido.status_code == 200, resolvido.text
    assert resolvido.json()["estado"] == "registrado"
    assert resolvido.json()["prova_evento"]["nProt"] == "135260000000055"
    assert (await cliente.get(f"/v2/nfe/documentos/{ref}", headers=cab)).json()["estado"] == (
        "cancelado"
    )
    gravados = (
        await sessao_db.scalars(select(NfeEvento).where(NfeEvento.tipo_evento == "110111"))
    ).all()
    assert len(gravados) == 1


async def test_carta_ja_registrada_localmente_nao_e_transmitida_de_novo(
    cliente, tenant_pronto, transporte_falso, sessao_db, monkeypatch
):
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    carta = {"correcao": "Corrigir o endereco de entrega para Rua B, 200"}
    pedido_evento = await _evento_com_queda_depois_do_registro(
        cliente, tenant_pronto, transporte_falso, monkeypatch, ref, chave,
        tipo="carta_correcao", dados=carta,
    )  # fmt: skip
    await _envelhecer(sessao_db, pedido_evento["idempotencia"])
    transporte_falso["impl"] = _proibido()
    cab = tenant_pronto["cabecalho"]
    rota = f"/v2/nfe/documentos/{ref}/eventos/{pedido_evento['idempotencia']}/reconsultar"

    assert (await cliente.post(rota, headers=cab)).json()["estado"] == "registrado"
    repetido = await cliente.post(
        f"/v2/nfe/documentos/{ref}/eventos", json=pedido_evento, headers=cab
    )
    assert repetido.status_code == 200 and repetido.json()["ja_existia"] is True


async def test_queda_depois_do_registro_cada_pedido_fica_com_o_proprio_evento(
    cliente, tenant_pronto, transporte_falso, sessao_db, monkeypatch
):
    """Duas cartas de mesmo texto caem entre o registro e o vínculo. A repetição não envia, e cada `idempotencia` fica
    com a sequência que ela própria registrou, em qualquer ordem de reconsulta."""
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    carta = {"correcao": "Corrigir o endereco de entrega para Rua B, 200"}
    pedidos = [
        await _evento_com_queda_depois_do_registro(
            cliente,
            tenant_pronto,
            transporte_falso,
            monkeypatch,
            ref,
            chave,
            tipo="carta_correcao",
            dados=carta,
        )
        for _ in range(2)
    ]
    transporte_falso["impl"] = _proibido()
    cab = tenant_pronto["cabecalho"]
    for pedido_evento in pedidos:
        repetido = await cliente.post(
            f"/v2/nfe/documentos/{ref}/eventos", json=pedido_evento, headers=cab
        )
        assert repetido.status_code == 200 and repetido.json()["ja_existia"] is True
        await _envelhecer(sessao_db, pedido_evento["idempotencia"])
    sequencias = {}
    for pedido_evento in reversed(pedidos):
        feito = await cliente.post(
            f"/v2/nfe/documentos/{ref}/eventos/{pedido_evento['idempotencia']}/reconsultar",
            headers=cab,
        )
        assert feito.json()["estado"] == "registrado", feito.text
        sequencias[pedido_evento["idempotencia"]] = feito.json()["sequencia"]
    assert [sequencias[p["idempotencia"]] for p in pedidos] == [1, 2]
    gravados = (
        await sessao_db.scalars(select(NfeEvento).where(NfeEvento.tipo_evento == "110110"))
    ).all()
    assert len(gravados) == 2


async def test_pedido_de_antes_do_vinculo_na_intencao_acha_o_registro_pelo_texto(
    cliente, tenant_pronto, transporte_falso, sessao_db, monkeypatch
):
    """`EventoV2` gravado antes de o serviço ligar a intenção (sem `nfe_evento_id`): a reconsulta acha o registro
    local de mesmo texto e não reenvia."""
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    # Antes, uma carta de outro texto, também sem ligação: a busca pelo texto passa por ela.
    outra = await _evento_com_queda_depois_do_registro(
        cliente,
        tenant_pronto,
        transporte_falso,
        monkeypatch,
        ref,
        chave,
        tipo="carta_correcao",
        dados={"correcao": "Corrigir o numero do endereco para 300"},
    )
    carta = {"correcao": "Corrigir o endereco de entrega para Rua B, 200"}
    pedido_evento = await _evento_com_queda_depois_do_registro(
        cliente,
        tenant_pronto,
        transporte_falso,
        monkeypatch,
        ref,
        chave,
        tipo="carta_correcao",
        dados=carta,
    )
    await sessao_db.execute(
        update(EventoV2)
        .where(EventoV2.idempotencia.in_([outra["idempotencia"], pedido_evento["idempotencia"]]))
        .values(nfe_evento_id=None)
    )
    # Naquela versão também não havia o instante do envio: quem data o registro é a prova.
    await sessao_db.execute(update(NfeEvento).values(ultimo_envio_em=None))
    await sessao_db.commit()
    await _envelhecer(sessao_db, pedido_evento["idempotencia"])
    transporte_falso["impl"] = _proibido()

    feito = await cliente.post(
        f"/v2/nfe/documentos/{ref}/eventos/{pedido_evento['idempotencia']}/reconsultar",
        headers=tenant_pronto["cabecalho"],
    )

    assert (feito.json()["estado"], feito.json()["sequencia"]) == ("registrado", 2), feito.text


async def test_carta_sem_registro_local_so_e_deste_pedido_com_o_mesmo_texto(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    """Pedido de antes de a intenção ser gravada: não há `NfeEvento`. A carta que a consulta lista é a deste pedido só
    quando o texto dela é o dele."""
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    cab = tenant_pronto["cabecalho"]
    enviados: list[str] = []

    async def cai(*, url, corpo, timeout_s):
        enviados.append(evento_enviado(corpo))
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    pedido_evento = {
        "tipo": "carta_correcao",
        "idempotencia": referencia(),
        "dados": {"correcao": "Corrigir o endereco de entrega para Rua B, 200"},
    }
    caiu = await cliente.post(f"/v2/nfe/documentos/{ref}/eventos", json=pedido_evento, headers=cab)
    assert caiu.status_code == 504, caiu.text
    await sessao_db.execute(delete(NfeEvento).where(NfeEvento.tipo_evento == "110110"))
    await sessao_db.commit()
    digest = await _digest(sessao_db, chave)
    rota = f"/v2/nfe/documentos/{ref}/eventos/{pedido_evento['idempotencia']}/reconsultar"

    async def reconsultar(carta: str, ha: int = 0) -> dict:
        registro = datetime.now(UTC) - timedelta(minutes=ha)
        prova = ret_evento(
            chave,
            tipo="110110",
            nprot="135260000000011",
            registrado_em=registro.isoformat(timespec="seconds"),
        )
        _responder(
            transporte_falso,
            situacao(chave, protocolo=prot_nfe(chave, digest), eventos=(carta + prova,)),
        )
        return (await cliente.post(rota, headers=cab)).json()

    de_outro_texto = await reconsultar(enviados[0].replace("Rua B, 200", "Rua C, 300"))
    assert de_outro_texto["estado"] == "situacao_incerta", de_outro_texto
    await _envelhecer(sessao_db, pedido_evento["idempotencia"])
    de_antes = await reconsultar(enviados[0], ha=30)
    assert de_antes["estado"] == "situacao_incerta", "a de mesmo texto, mas de antes do pedido"
    a_deste_pedido = await reconsultar(enviados[0])
    assert (a_deste_pedido["estado"], a_deste_pedido["sequencia"]) == ("registrado", 1)
    assert a_deste_pedido["prova_evento"]["nProt"] == "135260000000011"


async def test_carta_de_mesmo_texto_e_de_antes_do_pedido_nao_o_prova(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    """Carta X, carta Y e carta X de novo, que não saiu: a primeira, sem pedido ligado a ela, é de outro envio."""
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    cab = tenant_pronto["cabecalho"]
    texto = "Corrigir o endereco de entrega para Rua B, 200"

    async def registra(*, url, corpo, timeout_s):
        sequencia = int(re.search(rb"<nSeqEvento>(\d+)<", corpo)[1])
        return retorno_evento(
            chave=chave, tipo="110110", protocolo=f"13526000000001{sequencia}", sequencia=sequencia
        )

    transporte_falso["impl"] = registra
    for correcao in (texto, "Corrigir o numero do endereco para 300"):
        antes = await cliente.post(
            f"/v1/nfe/{chave}/carta-correcao", json={"correcao": correcao}, headers=cab
        )
        assert antes.status_code == 200, antes.text

    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    pedido_evento = {
        "tipo": "carta_correcao",
        "idempotencia": referencia(),
        "dados": {"correcao": texto},
    }
    rota = f"/v2/nfe/documentos/{ref}/eventos"
    assert (await cliente.post(rota, json=pedido_evento, headers=cab)).status_code == 504
    await sessao_db.execute(delete(NfeEvento).where(NfeEvento.cstat.is_(None)))
    await _envelhecer(sessao_db, pedido_evento["idempotencia"])
    digest = await _digest(sessao_db, chave)
    _responder(transporte_falso, situacao(chave, protocolo=prot_nfe(chave, digest)))

    lido = await cliente.post(f"{rota}/{pedido_evento['idempotencia']}/reconsultar", headers=cab)

    assert lido.json()["estado"] == "nao_registrado", lido.text


async def test_carta_de_fora_de_antes_do_pedido_nao_prova_a_intencao_de_outra_sequencia(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    """A intenção daqui está na sequência 1; a carta de mesmo texto que outro sistema registrou antes está na 2."""
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    cab = tenant_pronto["cabecalho"]
    enviados: list[str] = []

    async def cai(*, url, corpo, timeout_s):
        enviados.append(evento_enviado(corpo))
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    pedido_evento = {
        "tipo": "carta_correcao",
        "idempotencia": referencia(),
        "dados": {"correcao": "Corrigir o endereco de entrega para Rua B, 200"},
    }
    rota = f"/v2/nfe/documentos/{ref}/eventos"
    assert (await cliente.post(rota, json=pedido_evento, headers=cab)).status_code == 504
    await _envelhecer(sessao_db, pedido_evento["idempotencia"])
    digest = await _digest(sessao_db, chave)
    de_fora = (
        enviados[0]
        .replace("<nSeqEvento>1<", "<nSeqEvento>2<")
        .replace(f'110110{chave}01"', f'110110{chave}02"')
    )

    async def reconsultar(*eventos: str) -> dict:
        _responder(
            transporte_falso, situacao(chave, protocolo=prot_nfe(chave, digest), eventos=eventos)
        )
        idempotencia = pedido_evento["idempotencia"]
        return (await cliente.post(f"{rota}/{idempotencia}/reconsultar", headers=cab)).json()

    segunda = de_fora + ret_evento(
        chave,
        tipo="110110",
        sequencia=2,
        nprot="135260000000012",
        registrado_em=(datetime.now(UTC) - timedelta(minutes=30)).isoformat(timespec="seconds"),
    )
    assert (await reconsultar(segunda))["estado"] == "situacao_incerta"
    nossa = enviados[0] + ret_evento(chave, tipo="110110", nprot="135260000000011")
    lido = await reconsultar(segunda, nossa)
    assert (lido["estado"], lido["sequencia"]) == ("registrado", 1), lido


async def test_registro_local_orfao_sem_prova_nunca_vira_nao_registrado(
    cliente, tenant_pronto, transporte_falso, sessao_db, monkeypatch
):
    """573 (duplicidade) não traz prova própria: o evento fica incerto, nunca `nao_registrado`."""
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    pedido_evento = await _evento_com_queda_depois_do_registro(
        cliente, tenant_pronto, transporte_falso, monkeypatch, ref, chave,
        tipo="cancelamento", dados={"justificativa": JUSTIFICATIVA}, cstat="573",
    )  # fmt: skip
    await _envelhecer(sessao_db, pedido_evento["idempotencia"])
    digest = await _digest(sessao_db, chave)
    _responder(transporte_falso, situacao(chave, protocolo=prot_nfe(chave, digest)))

    resposta = await cliente.post(
        f"/v2/nfe/documentos/{ref}/eventos/{pedido_evento['idempotencia']}/reconsultar",
        headers=tenant_pronto["cabecalho"],
    )

    assert resposta.json()["estado"] == "situacao_incerta"


async def test_registro_local_de_outro_texto_nao_e_tomado_por_este_pedido(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    """Órfão com outro texto (outra carta) não conta: a ausência na autoridade ainda conclui `nao_registrado`."""
    await _consulta_cadastrada(sessao_db)
    corpo, doc = await _emitido(cliente, tenant_pronto, transporte_falso)
    ref, chave = corpo["referencia"], doc["chave"]
    cab = tenant_pronto["cabecalho"]

    async def registra(*, url, corpo, timeout_s):
        return retorno_evento(chave=chave, tipo="110110", protocolo="135260000000011")

    transporte_falso["impl"] = registra
    primeira = {
        "tipo": "carta_correcao",
        "idempotencia": referencia(),
        "dados": {"correcao": "Corrigir o endereco de entrega para Rua B, 200"},
    }
    await cliente.post(f"/v2/nfe/documentos/{ref}/eventos", json=primeira, headers=cab)
    # Desfaz o vínculo da primeira: o `NfeEvento` dela fica órfão, com o texto dela.
    await sessao_db.execute(
        update(EventoV2)
        .where(EventoV2.idempotencia == primeira["idempotencia"])
        .values(nfe_evento_id=None)
    )
    await sessao_db.commit()

    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    segunda = {
        "tipo": "carta_correcao",
        "idempotencia": referencia(),
        "dados": {"correcao": "Corrigir o numero do endereco para 300"},
    }
    await cliente.post(f"/v2/nfe/documentos/{ref}/eventos", json=segunda, headers=cab)
    await _envelhecer(sessao_db, segunda["idempotencia"])
    digest = await _digest(sessao_db, chave)
    _responder(transporte_falso, situacao(chave, protocolo=prot_nfe(chave, digest)))

    resposta = await cliente.post(
        f"/v2/nfe/documentos/{ref}/eventos/{segunda['idempotencia']}/reconsultar", headers=cab
    )

    assert resposta.json()["estado"] == "nao_registrado"


@pytest.mark.parametrize("caso", ["prova_incompleta", "sem_resposta"])
async def test_duas_reconsultas_do_documento_ao_mesmo_tempo(
    caso, cliente, tenant_pronto, transporte_falso, sessao_db
):
    """A segunda chega com a primeira na rede: as duas perguntam, nenhuma espera a outra, e o desfecho é um só."""
    await _consulta_cadastrada(sessao_db)
    if caso == "prova_incompleta":
        corpo, _ = await _incerto_com_protocolo(cliente, tenant_pronto, transporte_falso)
    else:

        async def cai(*, url, corpo, timeout_s):
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        corpo = pedido(ambiente="homologacao")
        emitido = await cliente.post(
            "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
        )
        assert emitido.status_code == 504, emitido.text
    chave = await sessao_db.scalar(select(FiscalDocument.chave))
    resposta_boa = situacao(chave, protocolo=prot_nfe(chave, await _digest(sessao_db, chave)))
    rota = f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar"
    no_meio = []

    async def responder(*, url, corpo, timeout_s):
        if not no_meio:
            no_meio.append(None)
            no_meio[0] = await cliente.post(rota, headers=tenant_pronto["cabecalho"])
        return resposta_boa

    transporte_falso["impl"] = responder
    primeira = await cliente.post(rota, headers=tenant_pronto["cabecalho"])
    assert primeira.status_code == no_meio[0].status_code == 200, primeira.text
    assert primeira.json()["estado"] == no_meio[0].json()["estado"] == "autorizado"
