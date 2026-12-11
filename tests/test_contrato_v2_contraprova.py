"""Contraprova da revisão DeepSeek do lote do contrato v2: cada achado vira teste que reproduz a afirmação.

Os que não procedem ficam como prova de que não procedem; os que procedem são vermelhos antes da correção.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from app.contrato_v2.simulador import SefazSimulada
from app.core.resiliencia import registro_padrao
from app.danfe import deterministico
from app.db.models.contrato_v2 import EventoV2
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree
from sqlalchemy import select

from tests.contrato_v2_comum import cabecalho, pedido, referencia, resposta_homologacao

NS = "http://www.portalfiscal.inf.br/nfe"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


def _contador(transporte_falso, *, responder=None):
    """Transporte que conta as chamadas e cai (timeout) depois de "enviar"."""
    chamadas: list[bytes] = []

    async def cai(*, url, corpo, timeout_s):
        chamadas.append(corpo)
        if responder is not None:
            return responder(corpo)
        raise TimeoutError("sem resposta depois de enviar")

    transporte_falso["impl"] = cai
    return chamadas


async def _emitido_homologacao(cliente, tenant, transporte_falso) -> tuple[dict, dict]:
    _contador(transporte_falso, responder=resposta_homologacao)
    corpo = pedido(ambiente="homologacao")
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )
    assert resposta.status_code == 201, resposta.text
    return corpo, resposta.json()


# ------------------------------------------------------------------ [ALTO] sem reenvio automático


async def test_emissao_com_timeout_depois_de_enviar_nao_reenvia(
    cliente, tenant_pronto, transporte_falso
):
    chamadas = _contador(transporte_falso)
    corpo = pedido(ambiente="homologacao")

    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )

    assert resposta.status_code == 504 and resposta.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
    assert len(chamadas) == 1
    consulta = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}", headers=tenant_pronto["cabecalho"]
    )
    assert consulta.json()["estado"] == "situacao_incerta"


async def test_evento_com_timeout_depois_de_enviar_nao_reenvia(
    cliente, tenant_pronto, transporte_falso
):
    corpo, _ = await _emitido_homologacao(cliente, tenant_pronto, transporte_falso)
    chamadas = _contador(transporte_falso)
    evento = {
        "tipo": "cancelamento",
        "idempotencia": referencia(),
        "dados": {"justificativa": "Cancelamento por erro de digitacao no pedido"},
    }

    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos",
        json=evento,
        headers=tenant_pronto["cabecalho"],
    )

    assert resposta.status_code == 504 and len(chamadas) == 1
    # Repetir o pedido não retransmite: devolve o evento incerto.
    repetido = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos",
        json=evento,
        headers=tenant_pronto["cabecalho"],
    )
    assert repetido.json()["estado"] == "situacao_incerta" and len(chamadas) == 1


async def test_inutilizacao_com_timeout_nao_reenvia_sozinha(
    cliente, tenant_pronto, transporte_falso
):
    chamadas = _contador(transporte_falso)
    corpo = {
        "referencia": referencia(),
        "ambiente": "homologacao",
        "uf": "GO",
        "serie": 50,
        "numero_inicial": 1,
        "numero_final": 2,
        "justificativa": "Numeracao pulada por falha no sistema do emissor",
        "ano": "26",
    }

    resposta = await cliente.post(
        "/v2/nfe/inutilizacoes", json=corpo, headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 504 and len(chamadas) == 1


@pytest.mark.parametrize("alvo", ["documento", "evento"])
async def test_reconsulta_com_timeout_faz_uma_chamada_so(
    cliente, tenant_pronto, transporte_falso, sessao_db, alvo
):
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
    cab = tenant_pronto["cabecalho"]
    if alvo == "documento":
        # Emissão que saiu sem resposta: documento incerto, sem protocolo.
        _contador(transporte_falso)
        corpo = pedido(ambiente="homologacao")
        await cliente.post("/v2/nfe/documentos", json=corpo, headers=cabecalho(cab, corpo))
        rota = f"/v2/nfe/documentos/{corpo['referencia']}/reconsultar"
    else:
        corpo, _ = await _emitido_homologacao(cliente, tenant_pronto, transporte_falso)
        _contador(transporte_falso)
        idempotencia = referencia()
        await cliente.post(
            f"/v2/nfe/documentos/{corpo['referencia']}/eventos",
            json={
                "tipo": "cancelamento",
                "idempotencia": idempotencia,
                "dados": {"justificativa": "Cancelamento por erro de digitacao no pedido"},
            },
            headers=cab,
        )
        rota = f"/v2/nfe/documentos/{corpo['referencia']}/eventos/{idempotencia}/reconsultar"
    chamadas = _contador(transporte_falso)

    resposta = await cliente.post(rota, headers=cab)

    assert resposta.status_code == 504 and len(chamadas) == 1
    assert all(b"consSitNFe" in corpo for corpo in chamadas)


# ------------------------------------------------------------------ [MÉDIO] simulador e emitente sem CNPJ


def test_simulador_nao_fabrica_campo_ausente_na_inutilizacao():
    pedido_cpf = (
        f'<inutNFe xmlns="{NS}" versao="4.00"><infInut Id="ID52261234567890155001000000001000000002">'
        "<tpAmb>2</tpAmb><xServ>INUTILIZAR</xServ><cUF>52</cUF><ano>26</ano><CPF>11144477735</CPF>"
        "<mod>55</mod><serie>1</serie><nNFIni>1</nNFIni><nNFFin>2</nNFFin>"
        "<xJust>Numeracao pulada por falha</xJust></infInut></inutNFe>"
    ).encode()
    retorno = SefazSimulada()._inutilizar(etree.fromstring(pedido_cpf))
    assert b"None" not in retorno and b"<CNPJ>" not in retorno


async def test_inutilizacao_sem_cnpj_no_certificado_e_recusada_antes_de_montar(
    cliente, tenant_pronto, transporte_falso, monkeypatch
):
    """O leiaute `inutNFe` 4.00 só tem CNPJ (TCnpj): emitente sem CNPJ é recusado antes do XML e da rede."""
    from app.api.v2 import operacoes

    async def sem_cnpj(*args, **kwargs):
        return SimpleNamespace(cnpj=None)

    monkeypatch.setattr(operacoes.certificados, "abrir_para_uso", sem_cnpj)
    chamadas = _contador(transporte_falso)
    resposta = await cliente.post(
        "/v2/nfe/inutilizacoes",
        json={
            "referencia": referencia(),
            "ambiente": "homologacao",
            "uf": "GO",
            "serie": 51,
            "numero_inicial": 1,
            "numero_final": 1,
            "justificativa": "Numeracao pulada por falha no sistema do emissor",
        },
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert "CNPJ" in resposta.json()["detail"] and chamadas == []


# ------------------------------------------------------------------ [MÉDIO] XML hostil


def test_data_do_pdf_ignora_xml_com_doctype_e_entidade():
    hostil = (
        b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
        b"<a><dhEmi>&x;</dhEmi></a>"
    )
    assert deterministico.momento_do_xml(hostil) is None


async def test_reconsulta_recusa_resposta_com_doctype(
    cliente, tenant_pronto, transporte_falso, sessao_db
):
    from tests.test_contrato_v2_reconsulta import _consulta_cadastrada, _evento_incerto

    await _consulta_cadastrada(sessao_db)
    corpo, _ = await _emitido_homologacao(cliente, tenant_pronto, transporte_falso)
    pedido_evento, _ = await _evento_incerto(
        cliente, tenant_pronto, transporte_falso, corpo["referencia"]
    )

    async def hostil(*, url, corpo, timeout_s):
        return (
            b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e "a">]>'
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            b'<retConsSitNFe xmlns="http://www.portalfiscal.inf.br/nfe">&e;</retConsSitNFe>'
            b"</soap:Body></soap:Envelope>"
        )

    transporte_falso["impl"] = hostil
    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos/{pedido_evento['idempotencia']}"
        "/reconsultar",
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 504
    estado = await sessao_db.scalar(
        select(EventoV2.estado).where(EventoV2.idempotencia == pedido_evento["idempotencia"])
    )
    assert estado == "situacao_incerta"
