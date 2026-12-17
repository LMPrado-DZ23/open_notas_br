"""Consulta de recibo da NFC-e (modelo 65) pela rota real: o desfecho do lote assíncrono.

A NFC-e emitida com `sincrono=false` recebe `105` e um `nRec`. Até aqui, o recibo só entrava numa fila local
com desfecho simulado pelo cliente (`/v1/nfce/{chave}/recibo/simular`): nada perguntava ao autorizador. Agora
`POST /v1/nfe/recibos/{recibo}?uf=..&modelo=65` faz o `consReciNFe` no endpoint `NFeRetAutorizacao` de modelo 65
da tabela e aplica o desfecho na NFC-e do tenant. O que se prova, com rota HTTP, PostgreSQL real e transporte
falso (respostas validadas no XSD oficial antes de usar):

- o pedido sai para o endpoint do **modelo 65** (não o do 55) e valida no `consReciNFe_v4.00.xsd`;
- `104` com `protNFe` 100 da chave grava protocolo e `procNFe` (validado no `procNFe_v4.00.xsd` e com a
  assinatura da NFC-e conferida contra o certificado do tenant), relidos depois de descartar o pool;
- `105` não altera nada; rejeição (`225`) não vira autorização;
- a mesma consulta com `modelo=55` não toca a NFC-e, e outro tenant com o mesmo recibo não alcança a nota;
- resposta tardia não rebaixa a NFC-e já autorizada.

Sem SEFAZ real: transporte falso.
"""

from __future__ import annotations

import pytest
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import dispose_engine, obter_sessionmaker
from lxml import etree
from sqlalchemy import select

from tests.nfe_comum import NS, retorno_nfe, tenant_com_escopo
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_nfce_emitir_rota import _endpoint_nfce, _pedido_nfce
from tests.verificacao_xmldsig import certificado_der, erros_xsd, verificar_assinatura

RECIBO = "523000000012345"
PROTOCOLO = "152260000000321"
URL_RECIBO_65 = "https://homologacao.sefaz.invalida/nfce/NFeRetAutorizacao4"
URL_RECIBO_55 = "https://homologacao.sefaz.invalida/nfe/NFeRetAutorizacao4"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"


def _envelope(interno: str) -> bytes:
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + interno.encode()
        + b"</soap:Body></soap:Envelope>"
    )


def ret_cons_reci(
    cstat: str, chaves: tuple[tuple[str, str], ...] = (), *, dig_val: str = "YWJjZA=="
) -> bytes:
    """`retConsReciNFe` sintético, validado no XSD oficial antes de sair do dublê.

    `dig_val` é o `DigestValue` da NFC-e enviada: a aplicação só aceita protocolo que bata com a assinatura.
    """
    protocolos = "".join(
        f'<protNFe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>GO-NFCE</verAplic>'
        f"<chNFe>{chave}</chNFe><dhRecbto>2026-12-12T10:00:00-03:00</dhRecbto>"
        + (f"<nProt>{PROTOCOLO}</nProt>" if situacao == "100" else "")
        + f"<digVal>{dig_val}</digVal><cStat>{situacao}</cStat>"
        f"<xMotivo>Situacao {situacao}</xMotivo></infProt></protNFe>"
        for chave, situacao in chaves
    )
    interno = (
        f'<retConsReciNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>GO-NFCE</verAplic>'
        f"<nRec>{RECIBO}</nRec><cStat>{cstat}</cStat><xMotivo>Lote {cstat}</xMotivo><cUF>52</cUF>"
        f"<dhRecbto>2026-12-12T10:00:00-03:00</dhRecbto>{protocolos}</retConsReciNFe>"
    )
    assert erros_xsd(interno.encode(), "nfe-4.00/retConsReciNFe_v4.00.xsd") == []
    return _envelope(interno)


@pytest.fixture
async def endpoints_recibo(sessao_db) -> None:
    await _endpoint_nfce(sessao_db)
    for modelo, url in (("65", URL_RECIBO_65), ("55", URL_RECIBO_55)):
        sessao_db.add(
            WebserviceSefaz(
                uf="GO",
                modelo=modelo,
                ambiente="2",
                servico=ServicoSefaz.NFE_RET_AUTORIZACAO,
                url=url,
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            )
        )
    await sessao_db.commit()


async def _emissor(cliente) -> dict:
    """Tenant com escopo de emissão e A1 de TESTE gerado aqui (o DER confere a assinatura)."""
    dados = await tenant_com_escopo(cliente)
    pfx = gerar_pfx()
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", pfx, "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=dados["cabecalho"],
    )
    assert enviado.status_code in (200, 201), enviado.text
    return {**dados, "cert_der": certificado_der(pfx, SENHA.decode())}


@pytest.fixture
async def nfce_em_processamento(cliente, endpoints_recibo, transporte_falso) -> dict:
    """NFC-e emitida com `sincrono=false`: o autorizador devolve `105` com o recibo."""
    emissor = await _emissor(cliente)
    enviado: dict[str, str] = {}

    async def lote_recebido(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raiz = etree.fromstring(corpo)
        assert raiz.xpath("//*[local-name()='indSinc']/text()") == ["0"]
        enviado["dig_val"] = raiz.findtext(f".//{{{NS_DSIG}}}DigestValue") or ""
        return retorno_nfe(
            f"<cStat>105</cStat><xMotivo>Lote em processamento</xMotivo><nRec>{RECIBO}</nRec>"
        )

    transporte_falso["impl"] = lote_recebido
    emitida = await cliente.post(
        "/v1/nfce/emitir",
        json=_pedido_nfce(sincrono=False),
        headers={**emissor["cabecalho"], "Idempotency-Key": "nfce-recibo-integracao-1"},
    )
    assert emitida.status_code == 201, emitida.text
    assert (emitida.json()["cstat"], emitida.json()["recibo"]) == ("105", RECIBO)
    return {**emissor, "chave": emitida.json()["chave"], "dig_val": enviado["dig_val"]}


class _Recibo:
    """Dublê da consulta de recibo: guarda URL e corpo e devolve as respostas na ordem."""

    def __init__(self, *respostas: bytes) -> None:
        self.respostas = list(respostas)
        self.pedidos: list[tuple[str, bytes]] = []

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.pedidos.append((url, corpo))
        return self.respostas.pop(0)


async def _consultar(cliente, cabecalho, *, modelo: str | None = "65"):
    params = {"uf": "GO"} | ({"modelo": modelo} if modelo else {})
    return await cliente.post(f"/v1/nfe/recibos/{RECIBO}", params=params, headers=cabecalho)


async def _documento(chave: str) -> FiscalDocument:
    async with obter_sessionmaker()() as sessao:
        documento = await sessao.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None
    return documento


class TestDesfecho:
    async def test_104_autoriza_a_nfce_pelo_endpoint_65_e_grava_procnfe_verificado(
        self, cliente, nfce_em_processamento, transporte_falso
    ) -> None:
        chave = nfce_em_processamento["chave"]
        dublê = _Recibo(
            ret_cons_reci("104", ((chave, "100"),), dig_val=nfce_em_processamento["dig_val"])
        )
        transporte_falso["impl"] = dublê

        resposta = await _consultar(cliente, nfce_em_processamento["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert (corpo["cstat"], corpo["processado"], corpo["autorizadas"]) == ("104", True, 1)
        assert corpo["chaves"] == [chave]

        ((url, enviado),) = dublê.pedidos
        assert url == URL_RECIBO_65, "o recibo da NFC-e vai ao NFeRetAutorizacao do modelo 65"
        pedido = etree.fromstring(enviado).find(f".//{{{NS}}}consReciNFe")
        assert pedido is not None
        assert erros_xsd(etree.tostring(pedido), "nfe-4.00/consReciNFe_v4.00.xsd") == []
        assert pedido.findtext(f"{{{NS}}}nRec") == RECIBO

        await dispose_engine()
        documento = await _documento(chave)
        assert documento.protocolo == PROTOCOLO
        assert documento.xml_autorizado is not None
        proc = documento.xml_autorizado.encode("utf-8")
        assert erros_xsd(proc, "nfe-4.00/procNFe_v4.00.xsd") == []
        assert etree.fromstring(proc).findtext(f".//{{{NS}}}ide/{{{NS}}}mod") == "65"
        alvo = verificar_assinatura(proc, nfce_em_processamento["cert_der"])
        assert etree.QName(alvo).localname == "infNFe"

    async def test_105_nao_muda_nada_e_rejeicao_nao_vira_autorizacao(
        self, cliente, nfce_em_processamento, transporte_falso
    ) -> None:
        chave = nfce_em_processamento["chave"]
        transporte_falso["impl"] = _Recibo(
            ret_cons_reci("105"), ret_cons_reci("104", ((chave, "225"),))
        )
        cab = nfce_em_processamento["cabecalho"]

        processando = await _consultar(cliente, cab)
        assert processando.status_code == 200, processando.text
        assert processando.json()["em_processamento"] is True
        assert (await _documento(chave)).protocolo is None

        rejeitada = await _consultar(cliente, cab)
        assert rejeitada.status_code == 200, rejeitada.text
        assert rejeitada.json()["autorizadas"] == 0
        documento = await _documento(chave)
        assert documento.protocolo is None and documento.xml_autorizado is None
        assert documento.codigo_status == "225"

    async def test_resposta_tardia_nao_rebaixa_a_nfce_autorizada(
        self, cliente, nfce_em_processamento, transporte_falso
    ) -> None:
        chave = nfce_em_processamento["chave"]
        transporte_falso["impl"] = _Recibo(
            ret_cons_reci("104", ((chave, "100"),), dig_val=nfce_em_processamento["dig_val"]),
            ret_cons_reci("104", ((chave, "225"),)),
        )
        cab = nfce_em_processamento["cabecalho"]
        assert (await _consultar(cliente, cab)).json()["autorizadas"] == 1
        assert (await _consultar(cliente, cab)).json()["autorizadas"] == 0
        documento = await _documento(chave)
        assert documento.protocolo == PROTOCOLO and documento.xml_autorizado is not None
        assert documento.codigo_status == "AUTORIZADA", "o 225 tardio não sobrescreve a autorização"


class TestSeparacao:
    async def test_modelo_55_nao_toca_a_nfce(
        self, cliente, nfce_em_processamento, transporte_falso
    ) -> None:
        chave = nfce_em_processamento["chave"]
        dublê = _Recibo(
            ret_cons_reci("104", ((chave, "100"),), dig_val=nfce_em_processamento["dig_val"])
        )
        transporte_falso["impl"] = dublê

        resposta = await _consultar(cliente, nfce_em_processamento["cabecalho"], modelo=None)

        assert resposta.status_code == 200, resposta.text
        assert dublê.pedidos[0][0] == URL_RECIBO_55, "sem modelo, a rota continua a da NF-e"
        assert resposta.json()["autorizadas"] == 0
        assert (await _documento(chave)).protocolo is None

    async def test_outro_tenant_com_o_mesmo_recibo_nao_alcanca_a_nota(
        self, cliente, nfce_em_processamento, transporte_falso
    ) -> None:
        chave = nfce_em_processamento["chave"]
        transporte_falso["impl"] = _Recibo(
            ret_cons_reci("104", ((chave, "100"),), dig_val=nfce_em_processamento["dig_val"])
        )
        outro = await _emissor(cliente)

        resposta = await _consultar(cliente, outro["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["autorizadas"] == 0
        assert (await _documento(chave)).protocolo is None

    async def test_modelo_fora_de_55_e_65_e_422(self, cliente, nfce_em_processamento) -> None:
        resposta = await _consultar(cliente, nfce_em_processamento["cabecalho"], modelo="57")
        assert resposta.status_code == 422, resposta.text
