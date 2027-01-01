"""Contraprova do lote de contingência: cada ponto do revisor, pela rota HTTP + PostgreSQL + transporte falso.

| Item | O que se prova aqui |
|---|---|
| 1, 2, 12 | EPEC sem resposta do AN: 504, NF-e e linha gravadas com trilha; o replay diz que o EPEC está pendente |
| 4 | replay de NF-e rejeitada pela SVC devolve a rejeição gravada, não "sem confirmação" |
| 5 | 204 (duplicidade) na transmissão posterior não vira `rejeitada`: fica para consultar e a consulta fecha |
| 6 | autorizada não regride |
| 7 | queda na transmissão grava trilha |
| 8 | EPEC 573 sem `chNFe` (opcional no XSD do retorno) é aceito; com outra chave, recusado |
| 9 | listagem com desempate estável pela chave |
| 10 | a fatura da NFC-e off-line fecha `AUTORIZADA`/`REJEITADA` como na emissão normal |
| 11 | `/v1/nfce/gerar` off-line devolve a contingência e grava trilha |
| 13 | `proc` de desenho com `versao`; XML assinado ausente é erro do catálogo |
| C1 | o `CHECK` de modelo (migration 0047) aceita CT-e (57) e CT-e OS (67) e recusa modelo sem contingência |
| C4 | EPEC só conta registrado com protocolo e data/hora juntos (MOC 7.0 Anexo II §3.9.3) |
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.contingencia import servico as contingencia
from app.contingencia.transmissao import perfil_de
from app.core.catalogo_erros import ErroDeCliente
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from lxml import etree
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from tests.contrato_v2_comum import situacao
from tests.golden_pdf import colapsar, texto_normalizado
from tests.nfe_comum import NS, retorno_evento, retorno_nfe
from tests.test_contingencia_mdfe import CHAVE as CHAVE_MDFE
from tests.test_contingencia_mdfe import payload as payload_mdfe
from tests.test_contingencia_nfce import (
    _emitir_offline,
    _offline,
    autorizar_com_protocolo_completo,
)
from tests.test_contingencia_nfe import (
    URL_AN,
    URL_SVC,
    URL_SVC_STATUS,
    Roteador,
    _cab,
    _chave_do_epec,
    _pedido,
    _status,
)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


@pytest.fixture
async def endpoints_nfce(sessao_db):
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    for servico in (ServicoSefaz.NFE_AUTORIZACAO, ServicoSefaz.NFE_CONSULTA_PROTOCOLO):
        sessao_db.add(
            WebserviceSefaz(
                uf="GO",
                modelo="65",
                ambiente="2",
                servico=servico,
                url="https://homologacao.sefaz.invalida/nfce/ws",
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            )
        )
    await sessao_db.commit()


@pytest.fixture
async def endpoints(sessao_db):
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    # As linhas da SVC dizem qual SVC atende a UF (sem isso o endereço é recusado: `contingencia.svc.url_na_svc`).
    for uf, servico, url, autorizador in (
        ("GO", ServicoSefaz.NFE_AUTORIZACAO_SVC, URL_SVC, "SVC-RS"),
        ("GO", ServicoSefaz.NFE_STATUS_SVC, URL_SVC_STATUS, "SVC-RS"),
        ("AN", ServicoSefaz.NFE_RECEPCAO_EVENTO, URL_AN, "AN"),
    ):
        sessao_db.add(
            WebserviceSefaz(
                uf=uf,
                modelo="55",
                ambiente="2",
                servico=servico,
                url=url,
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/webServices.aspx",
                autorizador=autorizador,
            )
        )
    await sessao_db.commit()


@pytest.fixture
def roteador(transporte_falso) -> Roteador:
    rota = Roteador()
    transporte_falso["impl"] = rota
    return rota


async def _acoes(sessao_db, chave: str) -> list[tuple[str, str | None]]:
    sessao_db.expire_all()
    eventos = (
        await sessao_db.scalars(
            select(AuditoriaEvento)
            .where(AuditoriaEvento.recurso_id == chave)
            .order_by(AuditoriaEvento.criado_em)
        )
    ).all()
    return [(e.acao, e.resultado) for e in eventos]


# ---------------------------------------------------------------- itens 1, 2 e 12


async def test_epec_sem_resposta_e_504_grava_trilha_e_o_replay_diz_que_o_epec_esta_pendente(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db
) -> None:
    roteador.respostas[URL_AN] = TimeoutError("AN fora")
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, "cp-epec-1")
    )
    assert resposta.status_code == 504
    assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    linha = await sessao_db.scalar(select(DocumentoContingencia))
    assert linha.status == "pendente" and linha.epec_protocolo is None
    chave = linha.chave
    assert ("contingencia.emitir", "pendente") in await _acoes(sessao_db, chave)

    replay = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, "cp-epec-1")
    )
    corpo = replay.json()
    assert replay.status_code == 201 and corpo["ja_existia"] is True
    assert corpo["autorizada"] is False
    assert corpo["motivo"].startswith("EPEC não registrado")
    assert corpo["proxima_acao"] == f"reenvie o EPEC em POST /v1/contingencia/{chave}/epec"
    assert corpo["contingencia"]["epec_protocolo"] is None


async def test_replay_com_epec_registrado_aponta_a_transmissao(
    cliente, tenant_pronto, endpoints, roteador: Roteador
) -> None:
    from tests.test_contingencia_nfe import epec_136

    roteador.respostas[URL_AN] = epec_136()
    primeira = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, "cp-epec-2")
    )
    replay = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, "cp-epec-2")
    )
    assert replay.json()["proxima_acao"].endswith(f"/{primeira.json()['chave']}/transmitir")


# ---------------------------------------------------------------- item 4


async def test_replay_de_rejeicao_da_svc_devolve_a_rejeicao_gravada(
    cliente, tenant_pronto, endpoints, roteador: Roteador
) -> None:
    roteador.respostas[URL_SVC_STATUS] = _status()
    roteador.respostas[URL_SVC] = retorno_nfe(
        "<cStat>225</cStat><xMotivo>Falha no Schema XML</xMotivo>"
    )
    primeira = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("7"), headers=_cab(tenant_pronto, "cp-svc-rej")
    )
    assert primeira.json()["contingencia"]["status"] == "rejeitada"
    enviados = len(roteador.enviados)
    replay = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("7"), headers=_cab(tenant_pronto, "cp-svc-rej")
    )
    assert replay.status_code == 201, replay.text
    assert replay.json()["ja_existia"] is True and replay.json()["cstat"] == "225"
    assert replay.json()["motivo"] == "Falha no Schema XML"
    assert len(roteador.enviados) == enviados


# ---------------------------------------------------------------- itens 5, 7 e 10


def _duplicidade() -> bytes:
    return retorno_nfe("<cStat>204</cStat><xMotivo>Rejeicao: Duplicidade de NF-e</xMotivo>")


async def test_duplicidade_apos_queda_nao_rejeita_e_a_consulta_fecha_com_o_proc(
    cliente,
    tenant_pronto,
    endpoints_nfce,
    transporte_falso,
    sessao_db,
) -> None:
    corpo = await _emitir_offline(cliente, tenant_pronto, "cp-dup-0001")
    chave = corpo["chave"]

    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    queda = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert queda.status_code == 504
    assert ("contingencia.transmitir", "sem_confirmacao") in await _acoes(sessao_db, chave)

    # A repetição consulta antes: o autorizador ainda não mostra a chave (217), e só então o documento é reenviado.
    async def nao_consta_e_duplicada(*, url, corpo, timeout_s):
        return situacao(chave, cstat="217") if b"<consSitNFe" in corpo else _duplicidade()

    transporte_falso["impl"] = nao_consta_e_duplicada
    dup = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert dup.status_code == 200, dup.text
    dados = dup.json()
    assert dados["autorizado"] is False and dados["cstat"] == "204"
    assert dados["contingencia"]["status"] == "sem_confirmacao"
    assert dados["proxima_acao"].endswith(f"POST /v1/nfce/{chave}/reconciliar?uf=GO")
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    id_fatura = documento.invoice_id
    fatura = await sessao_db.get(Invoice, id_fatura)
    assert fatura.status is StatusFatura.PROCESSANDO

    # A consulta da chave (o caminho do manual) grava o procNFe; a contingência acompanha.
    assinado = documento.xml_assinado.encode()
    resposta_autorizacao = await autorizar_com_protocolo_completo(
        url="", corpo=retorno_envelope(assinado), timeout_s=1
    )
    prot = etree.fromstring(resposta_autorizacao).find(f".//{{{NS}}}protNFe")
    # digVal do protocolo = DigestValue da assinatura (a reconciliação confere: nfeproc_verificacao).
    digest = etree.fromstring(assinado).findtext(
        ".//{http://www.w3.org/2000/09/xmldsig#}DigestValue"
    )
    prot.find(f".//{{{NS}}}digVal").text = digest
    transporte_falso["impl"] = None
    transporte_falso["resposta"] = situacao(
        chave, cstat="100", protocolo=etree.tostring(prot, encoding="unicode")
    )
    reconciliada = await cliente.post(
        f"/v1/nfce/{chave}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
    )
    assert reconciliada.status_code == 200, reconciliada.text
    assert reconciliada.json()["autorizada"] is True
    estado = await cliente.get(f"/v1/contingencia/{chave}", headers=tenant_pronto["cabecalho"])
    assert estado.json()["status"] == "autorizada"
    sessao_db.expire_all()
    fatura = await sessao_db.get(Invoice, id_fatura)
    assert fatura.status is StatusFatura.AUTORIZADA
    assert ("contingencia.sincronizar", "autorizada") in await _acoes(sessao_db, chave)
    pdf = await cliente.get(
        f"/v1/contingencia/{chave}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert pdf.status_code == 200


def retorno_envelope(assinado: bytes) -> bytes:
    """O corpo que o autorizador receberia: só o `infNFe/@Id` importa para o fake montar o protocolo."""
    return b"<enviNFe xmlns='" + NS.encode() + b"'>" + assinado.split(b"?>", 1)[-1] + b"</enviNFe>"


async def test_fatura_da_nfce_off_line_fecha_autorizada_ou_rejeitada(
    cliente,
    tenant_pronto,
    endpoints_nfce,
    transporte_falso,
    sessao_db,
) -> None:
    autorizada = (await _emitir_offline(cliente, tenant_pronto, "cp-fat-0001"))["chave"]
    rejeitada = (await _emitir_offline(cliente, tenant_pronto, "cp-fat-0002"))["chave"]
    transporte_falso["impl"] = autorizar_com_protocolo_completo
    await cliente.post(
        f"/v1/contingencia/{autorizada}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    transporte_falso["impl"] = None
    transporte_falso["resposta"] = retorno_nfe(
        "<cStat>225</cStat><xMotivo>Falha no Schema</xMotivo>"
    )
    await cliente.post(
        f"/v1/contingencia/{rejeitada}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    sessao_db.expire_all()
    for chave, esperado in (
        (autorizada, StatusFatura.AUTORIZADA),
        (rejeitada, StatusFatura.REJEITADA),
    ):
        documento = await sessao_db.scalar(
            select(FiscalDocument).where(FiscalDocument.chave == chave)
        )
        assert (await sessao_db.get(Invoice, documento.invoice_id)).status is esperado


async def test_mdfe_duplicidade_manda_consultar_e_o_documento_autorizado_sincroniza(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    sessao_db.add(
        WebserviceSefaz(
            modelo="58",
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.MDFE_RECEPCAO_SINC,
            url="https://mdfe-homologacao.svrs.rs.gov.br/ws/MDFeRecepcaoSinc/MDFeRecepcaoSinc.asmx",
            versao_layout="3.00",
            versao_soap="1.2",
            fonte_url="https://dfe-portal.svrs.rs.gov.br/mdfe/Servicos",
        )
    )
    await sessao_db.commit()
    await cliente.post(
        "/v1/transportes/mdfe/emitir", json=payload_mdfe(), headers=tenant_pronto["cabecalho"]
    )
    ret = (
        b'<?xml version="1.0" encoding="UTF-8"?><soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope">'
        b'<soap:Body><retMDFe xmlns="http://www.portalfiscal.inf.br/mdfe" versao="3.00"><tpAmb>2</tpAmb>'
        b"<cUF>52</cUF><verAplic>SVRS</verAplic><cStat>204</cStat>"
        b"<xMotivo>Rejeicao: Duplicidade de MDFe [nProt:958260000000077]</xMotivo></retMDFe>"
        b"</soap:Body></soap:Envelope>"
    )
    transporte_falso["resposta"] = ret
    dup = await cliente.post(
        f"/v1/contingencia/{CHAVE_MDFE}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert dup.json()["contingencia"]["status"] == "sem_confirmacao"
    assert dup.json()["proxima_acao"].endswith(
        f"GET /v1/transportes/consulta?documento=mdfe&chave={CHAVE_MDFE}&uf=GO&ambiente=2"
    )
    documento = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.chave == CHAVE_MDFE)
    )
    # No MDF-e a prova é o XML, que a consulta grava junto com o protocolo.
    documento.protocolo = "958260000000077"
    documento.xml_autorizado = "<mdfeProc/>"
    await sessao_db.commit()

    async def proibido(*, url, corpo, timeout_s):
        raise AssertionError("autorizado por consulta: não retransmite")

    transporte_falso["impl"] = proibido
    de_novo = await cliente.post(
        f"/v1/contingencia/{CHAVE_MDFE}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert de_novo.json()["ja_autorizado"] is True
    assert de_novo.json()["protocolo"] == "958260000000077"


# ---------------------------------------------------------------- item 6


def test_autorizada_nao_regride() -> None:
    linha = DocumentoContingencia(status="autorizada", tentativas=1)
    contingencia.anotar_tentativa(linha, cstat="539", motivo="duplicidade", autorizada=False)
    assert linha.status == "autorizada" and linha.tentativas == 1


def test_aceite_sem_protocolo_nao_apaga_o_registro_que_ja_esta_guardado() -> None:
    registrado_em = datetime(2027, 1, 1, 12, tzinfo=UTC)
    linha = DocumentoContingencia(epec_protocolo="1" * 15, epec_registrado_em=registrado_em)
    contingencia.anotar_epec(
        linha, aceito=True, cstat="573", motivo="Duplicidade de evento", protocolo=None
    )
    assert contingencia.epec_registro(linha) == ("1" * 15, registrado_em)
    assert linha.epec_motivo == "Duplicidade de evento"
    assert linha.status == "pendente"


# ---------------------------------------------------------------- item 8


@pytest.mark.parametrize(
    ("chave_no_retorno", "status"), [(None, "pendente"), ("outra", "pendente")]
)
async def test_epec_573_sem_chave_ou_com_outra_chave_fica_a_confirmar(
    cliente, tenant_pronto, endpoints, roteador: Roteador, chave_no_retorno, status
) -> None:
    async def responde(*, url, corpo, timeout_s):
        chave = _chave_do_epec(corpo)
        texto = retorno_evento(
            chave=chave, tipo="110140", cstat="573", motivo="Duplicidade de evento"
        )
        if chave_no_retorno is None:
            return texto.replace(f"<chNFe>{chave}</chNFe>".encode(), b"")
        return texto.replace(chave.encode(), b"1" * 44)

    roteador.respostas[URL_AN] = responde
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, f"cp-573-{status}")
    )
    # 573 só conta como duplicidade deste EPEC com a chave presente e igual (29f3ba8,
    # tests/test_epec_identificacao_retorno.py): sem ela, ou com outra, a linha fica pendente sem protocolo.
    assert resposta.json()["contingencia"]["status"] == status
    assert resposta.json()["contingencia"]["epec_protocolo"] is None


# ---------------------------------------------------------------- item 9


async def test_listagem_desempata_pela_chave(cliente, tenant_pronto, sessao_db) -> None:
    primeiro = (await _emitir_offline(cliente, tenant_pronto, "cp-ord-0001"))["chave"]
    segundo = (await _emitir_offline(cliente, tenant_pronto, "cp-ord-0002"))["chave"]
    momento = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
    for linha in (await sessao_db.scalars(select(DocumentoContingencia))).all():
        linha.emitido_em = momento
        linha.prazo_transmissao = momento
    await sessao_db.commit()
    lista = await cliente.get("/v1/contingencia", headers=tenant_pronto["cabecalho"])
    assert [item["chave"] for item in lista.json()] == sorted([primeiro, segundo])


# ---------------------------------------------------------------- item 11


async def test_gerar_off_line_devolve_a_contingencia_e_grava_trilha(
    cliente, tenant_pronto, sessao_db
) -> None:
    resposta = await cliente.post(
        "/v1/nfce/gerar", json=_offline(), headers=tenant_pronto["cabecalho"]
    )
    corpo = resposta.json()
    assert corpo["contingencia"]["status"] == "pendente" and corpo["contingencia"]["tp_emis"] == "9"
    assert ("contingencia.emitir", "pendente") in await _acoes(sessao_db, corpo["chave"])


# ---------------------------------------------------------------- item 13 e menores


async def test_pdf_que_nao_sai_e_erro_do_catalogo(cliente, tenant_pronto, monkeypatch) -> None:
    from app.api.v1 import contingencia
    from app.danfe import ErroRepresentacao

    chave = (await _emitir_offline(cliente, tenant_pronto, "cp-pdf-0001"))["chave"]

    def falha(*_a, **_k) -> bytes:
        raise ErroRepresentacao("a geração do PDF passou de 30 s e foi interrompida")

    monkeypatch.setattr(contingencia, "gerar_representacao", falha)
    resposta = await cliente.get(
        f"/v1/contingencia/{chave}/representacao", headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"
    assert "passou de 30 s" in resposta.json()["detail"]


async def test_sem_xml_assinado_e_erro_do_catalogo(cliente, tenant_pronto, sessao_db) -> None:
    chave = (await _emitir_offline(cliente, tenant_pronto, "cp-xml-0001"))["chave"]
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    documento.xml_assinado = None
    await sessao_db.commit()
    for metodo, caminho in (
        ("get", f"/v1/contingencia/{chave}/representacao"),
        ("post", f"/v1/contingencia/{chave}/transmitir"),
    ):
        resposta = await getattr(cliente, metodo)(caminho, headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 409, (caminho, resposta.text)
        assert resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"


def test_proc_de_desenho_leva_a_versao_do_leiaute() -> None:
    from app.api.v1.contingencia import _embrulhar

    nfe = f'<NFe xmlns="{NS}"><infNFe Id="NFe1"/></NFe>'.encode()
    raiz = etree.fromstring(_embrulhar(nfe, "nfeProc", NS, "4.00"))
    assert raiz.get("versao") == "4.00" and raiz[0].tag == f"{{{NS}}}NFe"


def test_modelo_sem_perfil_de_transmissao_e_erro_de_dominio() -> None:
    """Modelo sem contingência com transmissão posterior não tem perfil."""
    with pytest.raises(ErroDeCliente) as erro:
        perfil_de("64")
    assert erro.value.codigo.value == "CONTINGENCIA_NAO_SUPORTADA"


# ---------------------------------------------------------------- C1: 55, 57, 58, 65 e 67 têm linha


@pytest.mark.parametrize(("modelo", "aceito"), [("57", True), ("67", True), ("59", False)])
async def test_check_de_modelo_aceita_cte_e_cteos(
    cliente, tenant_pronto, endpoints_nfce, sessao_db, modelo: str, aceito: bool
) -> None:
    await _emitir_offline(cliente, tenant_pronto, f"c1-banco-{modelo}")
    linha = await sessao_db.scalar(select(DocumentoContingencia))
    linha.modelo = modelo
    if aceito:
        await sessao_db.commit()
        return
    with pytest.raises(IntegrityError, match="ck_documentos_contingencia_modelo"):
        await sessao_db.commit()
    await sessao_db.rollback()


# ---------------------------------------------------------------- C4: EPEC com protocolo e data juntos


def _sem_data(texto: bytes) -> bytes:
    return texto.replace(b"<dhRegEvento>2026-12-02T12:00:00-03:00</dhRegEvento>", b"")


def _data_sem_fuso(texto: bytes) -> bytes:
    return texto.replace(b"2026-12-02T12:00:00-03:00", b"2026-12-02T12:00:00")


def _epec_com(ajuste, **kwargs):
    async def responde(*, url, corpo, timeout_s):
        texto = retorno_evento(chave=_chave_do_epec(corpo), tipo="110140", **kwargs)
        return ajuste(texto)

    return responde


async def _danfe(cliente, tenant_pronto, chave: str):
    return await cliente.get(
        f"/v1/contingencia/{chave}/representacao", headers=tenant_pronto["cabecalho"]
    )


@pytest.mark.parametrize("ajuste", [_sem_data, _data_sem_fuso], ids=["sem-data", "data-sem-fuso"])
async def test_epec_sem_data_do_registro_nao_conta_como_registrado(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db, ajuste
) -> None:
    roteador.respostas[URL_AN] = _epec_com(ajuste, cstat="136", motivo="Evento registrado")
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, f"c4-{ajuste.__name__}")
    )
    cont = resposta.json()["contingencia"]
    chave = resposta.json()["chave"]
    assert cont["status"] == "pendente" and cont["epec_cstat"] == "136"
    assert cont["epec_protocolo"] is None and cont["epec_registrado_em"] is None
    assert resposta.json()["motivo"].startswith("EPEC não registrado")

    bloqueado = await _danfe(cliente, tenant_pronto, chave)
    assert bloqueado.status_code == 409
    assert bloqueado.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"

    # Repetido o envio, com protocolo e data, o DANFE sai com os dois no campo 2.
    roteador.respostas[URL_AN] = _epec_com(lambda texto: texto, cstat="573", motivo="Duplicidade")
    reenvio = await cliente.post(
        f"/v1/contingencia/{chave}/epec", headers=tenant_pronto["cabecalho"]
    )
    assert reenvio.status_code == 200, reenvio.text
    danfe = await _danfe(cliente, tenant_pronto, chave)
    assert danfe.status_code == 200
    assert "135260000000099 02/12/2026 12:00:00" in colapsar(texto_normalizado(danfe.content))


@pytest.mark.parametrize(
    ("ajuste", "kwargs"),
    [
        (_sem_data, {"protocolo": "135260000000077"}),
        (lambda texto: texto.replace(b"<nProt>135260000000099</nProt>", b""), {}),
        (_sem_data, {}),
    ],
    ids=["protocolo-novo-sem-data", "data-sem-protocolo", "retorno-vazio"],
)
async def test_573_incompleto_nao_apaga_nem_mistura_o_que_ja_esta_gravado(
    cliente, tenant_pronto, endpoints, roteador: Roteador, ajuste, kwargs
) -> None:
    roteador.respostas[URL_AN] = _epec_com(lambda texto: texto, cstat="136", motivo="Registrado")
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("4"), headers=_cab(tenant_pronto, "c4-573")
    )
    chave = resposta.json()["chave"]
    gravado = resposta.json()["contingencia"]
    assert gravado["epec_protocolo"] == "135260000000099"

    roteador.respostas[URL_AN] = _epec_com(
        lambda texto: ajuste(texto).replace(
            b"2026-12-02T12:00:00-03:00", b"2026-12-03T09:00:00-03:00"
        ),
        cstat="573",
        motivo="Duplicidade de evento",
        **kwargs,
    )
    repetido = await cliente.post(
        f"/v1/contingencia/{chave}/epec", headers=tenant_pronto["cabecalho"]
    )
    assert repetido.status_code == 200, repetido.text
    assert repetido.json()["epec_protocolo"] == gravado["epec_protocolo"]
    assert datetime.fromisoformat(repetido.json()["epec_registrado_em"]) == datetime.fromisoformat(
        gravado["epec_registrado_em"]
    )
    danfe = await _danfe(cliente, tenant_pronto, chave)
    assert "135260000000099 02/12/2026 12:00:00" in colapsar(texto_normalizado(danfe.content))


def test_danfe_de_epec_exige_protocolo_e_data_na_informacao() -> None:
    from app.danfe.comum import InfoContingencia, dados_de_contingencia, epec_registrado

    for info, esperado in (
        (InfoContingencia(epec_protocolo="1", epec_data="02/12/2026 12:00:00"), True),
        (InfoContingencia(epec_protocolo="1"), False),
        (InfoContingencia(epec_data="02/12/2026 12:00:00"), False),
    ):
        with dados_de_contingencia(info):
            assert epec_registrado("nfe", "4", "") is esperado
