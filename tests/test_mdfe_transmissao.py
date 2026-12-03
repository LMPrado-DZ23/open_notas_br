"""`POST /v1/transportes/mdfe/emitir`: MDF-e com protocolo e `mdfeProc` gravados.

Mesmo desenho do CT-e, com o que é específico do MDF-e:

- UF do **início** da viagem decide o autorizador (`uf_inicio`), não a do emitente;
- `cStat 100` sem `protMDFe` não vira autorizado;
- rejeição persiste motivo; timeout grava `SEM_CONF`;
- sem certificado, sem endpoint e produção sem credenciamento recusam antes de qualquer chamada externa.
"""

from __future__ import annotations

import pytest
from app.db.models.invoice import FiscalDocument
from sqlalchemy import select

from tests.test_transporte_schemas import TestMDFeIn

NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
CHAVE = "52261211222333000181580010000000011000000027"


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
        documento = (
            await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
        ).scalar_one()
        assert documento.codigo_status == "SEM_CONF"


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

    async def test_producao_sem_credenciamento(self, cliente, tenant_pronto, endpoint_mdfe) -> None:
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
