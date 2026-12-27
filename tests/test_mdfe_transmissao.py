"""`POST /v1/transportes/mdfe/emitir`: MDF-e com protocolo e `mdfeProc` gravados.

Mesmo desenho do CT-e, com o que é específico do MDF-e:

- UF do **início** da viagem decide o autorizador (`uf_inicio`), não a do emitente;
- `cStat 100` sem `protMDFe` não vira autorizado;
- rejeição persiste motivo; timeout grava `SEM_CONF` (504); SOAP Fault é 502 `AUTORIZADOR_RECUSOU` sem gravar;
- sem certificado, sem endpoint e produção sem credenciamento recusam antes de qualquer chamada externa.
"""

from __future__ import annotations

import pytest
from app.db.models.invoice import FiscalDocument
from sqlalchemy import select

from tests.nfe_comum import habilitar_producao
from tests.test_transporte_schemas import CHAVE_MDFE, TestMDFeIn

NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
CHAVE = CHAVE_MDFE


def ret_mdfe(cstat: str = "100", *, com_protocolo: bool = True) -> bytes:
    protocolo = ""
    if com_protocolo:
        protocolo = (
            f'<protMDFe versao="3.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
            f"<chMDFe>{CHAVE}</chMDFe><dhRecbto>2026-12-03T10:00:00-03:00</dhRecbto>"
            f"<nProt>135260000000077</nProt><digVal>YWJjZA==</digVal><cStat>{cstat}</cStat>"
            f"<xMotivo>Autorizado o uso do MDF-e</xMotivo></infProt></protMDFe>"
        )
    retorno = (
        f'<retMDFe xmlns="{NS_MDFE}" versao="3.00"><tpAmb>2</tpAmb><cUF>52</cUF><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Autorizado o uso do MDF-e</xMotivo>{protocolo}</retMDFe>"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f"{retorno}</soap:Body></soap:Envelope>"
    ).encode()


def payload(**extra) -> dict:
    base = TestMDFeIn().base()
    base.update({"chave": CHAVE})
    base.update(extra)
    return base


@pytest.fixture
async def endpoint_mdfe(sessao_db):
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
            fonte_url="https://www.mdfe.fazenda.gov.br/portal/listaConteudo.aspx",
            autorizador="SVRS",
        )
    )
    await sessao_db.commit()


class TestAmbienteDaEmissao:
    """Emissão em produção: `ide/tpAmb`, QR Code e endpoint dizem produção, e o documento grava produção."""

    async def test_producao_declara_1_e_usa_o_endpoint_de_producao(
        self, cliente, tenant_pronto, transporte_falso, sessao_db
    ) -> None:
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
        from lxml import etree

        await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "mdfe")
        url_producao = "https://mdfe.svrs.rs.gov.br/ws/MDFeRecepcaoSinc/MDFeRecepcaoSinc.asmx"
        sessao_db.add(
            WebserviceSefaz(
                modelo="58",
                uf="GO",
                ambiente="1",
                servico=ServicoSefaz.MDFE_RECEPCAO_SINC,
                url=url_producao,
                versao_layout="3.00",
                versao_soap="1.2",
                fonte_url="https://dfe-portal.svrs.rs.gov.br/mdfe/Servicos",
                autorizador="SVRS",
            )
        )
        await sessao_db.commit()
        enviados: list[dict] = []

        async def captura(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            enviados.append({"url": url, "corpo": corpo})
            return ret_mdfe(cstat="244", com_protocolo=False)

        transporte_falso["impl"] = captura
        resposta = await cliente.post(
            "/v1/transportes/mdfe/emitir",
            json=payload(ambiente="producao"),
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        (enviado,) = enviados
        assert enviado["url"] == url_producao
        import base64
        import gzip

        texto = etree.fromstring(enviado["corpo"]).find(".//{*}mdfeDadosMsg").text
        mdfe = etree.fromstring(gzip.decompress(base64.b64decode(texto)))
        assert mdfe.findtext(".//{*}ide/{*}tpAmb") == "1"
        assert mdfe.findtext(".//{*}qrCodMDFe").endswith("&tpAmb=1")
        documento = (
            await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
        ).scalar_one()
        assert documento.ambiente == "producao"


class TestAutorizacao:
    async def test_cstat_100_grava_proc(
        self, cliente, tenant_pronto, endpoint_mdfe, transporte_falso, sessao_db
    ) -> None:
        transporte_falso["resposta"] = ret_mdfe()

        resposta = await cliente.post(
            "/v1/transportes/mdfe/emitir",
            json=payload(),
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["autorizado"] is True
        assert corpo["protocolo"] == "135260000000077"

        documento = (
            await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
        ).scalar_one()
        assert documento.tipo_documento == "mdfe"
        assert documento.codigo_status == "100"
        assert documento.xml_autorizado is not None
        assert "<mdfeProc" in documento.xml_autorizado
        assert "protMDFe" in documento.xml_autorizado

    async def test_sem_protocolo_nao_autoriza(
        self, cliente, tenant_pronto, endpoint_mdfe, transporte_falso
    ) -> None:
        transporte_falso["resposta"] = ret_mdfe(com_protocolo=False)

        resposta = await cliente.post(
            "/v1/transportes/mdfe/emitir", json=payload(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert "sem protocolo" in resposta.json()["detail"]

    async def test_rejeicao_persiste_motivo(
        self, cliente, tenant_pronto, endpoint_mdfe, transporte_falso, sessao_db
    ) -> None:
        transporte_falso["resposta"] = ret_mdfe(cstat="244", com_protocolo=False)

        resposta = await cliente.post(
            "/v1/transportes/mdfe/emitir", json=payload(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["autorizado"] is False
        documento = (
            await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
        ).scalar_one()
        assert documento.codigo_status == "244"
        assert documento.xml_autorizado is None

    async def test_timeout_grava_sem_confirmacao(
        self, cliente, tenant_pronto, endpoint_mdfe, transporte_falso, sessao_db
    ) -> None:
        from app.nfe.transporte import ErroTransporte

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise ErroTransporte("timeout")

        transporte_falso["impl"] = cai

        resposta = await cliente.post(
            "/v1/transportes/mdfe/emitir", json=payload(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert resposta.json()["retryable"] is True
        documento = (
            await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
        ).scalar_one()
        assert documento.codigo_status == "SEM_CONF"

    async def test_soap_fault_fica_sem_confirmacao_como_a_queda(
        self, cliente, tenant_pronto, endpoint_mdfe, transporte_falso, sessao_db
    ) -> None:
        """SOAP Fault: não prova que o MDF-e não foi recebido. Como a queda: desfecho desconhecido, gravado sem
        confirmação, e a consulta pela chave decide."""
        transporte_falso["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            b'<soap:Reason><soap:Text xml:lang="pt">falha interna</soap:Text></soap:Reason>'
            b"</soap:Fault></soap:Body></soap:Envelope>"
        )

        resposta = await cliente.post(
            "/v1/transportes/mdfe/emitir", json=payload(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert resposta.json()["retryable"] is True
        gravado = await sessao_db.scalar(
            select(FiscalDocument).where(FiscalDocument.chave == CHAVE)
        )
        assert gravado is not None and gravado.codigo_status == "SEM_CONF"


class TestRecusas:
    async def test_sem_certificado(self, cliente, sessao_db, endpoint_mdfe) -> None:
        from tests.nfe_comum import tenant_com_escopo

        sem_certificado = await tenant_com_escopo(cliente)
        resposta = await cliente.post(
            "/v1/transportes/mdfe/emitir",
            json=payload(),
            headers=sem_certificado["cabecalho"],
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"

    async def test_sem_endpoint(self, cliente, tenant_pronto, transporte_falso) -> None:
        resposta = await cliente.post(
            "/v1/transportes/mdfe/emitir", json=payload(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 501
        assert "MDF-e" in resposta.json()["detail"]

    async def test_producao_sem_credenciamento(
        self, cliente, sessao_db, tenant_pronto, endpoint_mdfe
    ) -> None:
        await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "mdfe")
        resposta = await cliente.post(
            "/v1/transportes/mdfe/emitir",
            json=payload(ambiente="producao"),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 501
        assert "producao" in resposta.json()["detail"]

    async def test_payload_invalido(self, cliente, tenant_pronto, endpoint_mdfe) -> None:
        dados = payload()
        dados["uf_inicio"] = "G"
        resposta = await cliente.post(
            "/v1/transportes/mdfe/emitir", json=dados, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422

    async def test_sem_chave_e_401(self, cliente) -> None:
        assert (
            await cliente.post("/v1/transportes/mdfe/emitir", json=payload())
        ).status_code == 401
