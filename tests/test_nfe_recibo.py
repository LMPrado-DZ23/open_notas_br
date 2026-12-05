"""Consulta de recibo: o desfecho do lote assíncrono (`105`).

O que se prova:

- o pedido `consReciNFe` **valida no XSD oficial** antes de sair;
- `104` (lote processado) traz o desfecho por chave e **aplica** no documento: protocolo + `procNFe`;
- `105` (em processamento) não altera nada — resposta legítima, pede nova consulta depois;
- chave de **outro tenant** no retorno é ignorada: o retorno é do lote, não da nossa carteira;
- recibo malformado → 422; UF sem endpoint → 501; timeout → 504;
- a rota grava auditoria.
"""

from __future__ import annotations

import uuid

import pytest
from app.api.v1 import nfe_emissao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.invoice import FiscalDocument
from app.nfe import reconciliacao
from app.nfe.nfeproc_verificacao import NfeProcVerificado
from app.nfe.recibo import (
    ResultadoPorChave,
    ResultadoRecibo,
    interpretar_retorno,
    montar_consReciNFe,
    validar_pedido,
)
from app.nfe.validacao import ErroValidacaoNFe
from sqlalchemy import select

RECIBO = "123456789012345"
CHAVE = "5" * 44
OUTRA_CHAVE = "7" * 44
PROTOCOLO = "135260000000077"


def retorno(
    *, cstat: str = "104", chaves: tuple[tuple[str, str], ...] = ((CHAVE, "100"),)
) -> bytes:
    ns = "http://www.portalfiscal.inf.br/nfe"
    protocolos = "".join(
        f'<protNFe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<chNFe>{chave}</chNFe><dhRecbto>2026-12-02T10:00:00-03:00</dhRecbto>"
        f"<nProt>{PROTOCOLO}</nProt><digVal>YWJjZA==</digVal><cStat>{cstat_chave}</cStat>"
        f"<xMotivo>Situacao {cstat_chave}</xMotivo></infProt></protNFe>"
        for chave, cstat_chave in chaves
    )
    return (
        f'<?xml version="1.0" encoding="utf-8"?><retConsReciNFe xmlns="{ns}" versao="4.00">'
        f"<tpAmb>2</tpAmb><verAplic>SVRS</verAplic><nRec>{RECIBO}</nRec>"
        f"<cStat>{cstat}</cStat><xMotivo>Lote processado</xMotivo><cUF>52</cUF>"
        f"<dhRecbto>2026-12-02T10:00:00-03:00</dhRecbto>{protocolos}"
        f"</retConsReciNFe>"
    ).encode()


class TransporteResposta:
    def __init__(self, corpo: bytes) -> None:
        self.corpo = corpo

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        limpo = self.corpo
        if limpo.startswith(b"<?xml"):
            limpo = limpo[limpo.index(b"?>") + 2 :].lstrip()
        return (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            + limpo
            + b"</soap:Body></soap:Envelope>"
        )


class TestLeiaute:
    def test_pedido_valida_no_xsd_oficial(self) -> None:
        xml = montar_consReciNFe(recibo=RECIBO)
        validar_pedido(xml)
        assert RECIBO.encode() in xml

    def test_recibo_invalido_recusa(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="recibo"):
            montar_consReciNFe(recibo="abc")

    def test_104_traz_desfecho_por_chave(self) -> None:
        resultado = interpretar_retorno(retorno())
        assert resultado.processado is True
        assert len(resultado.resultados) == 1
        assert resultado.resultados[0].chave == CHAVE
        assert resultado.resultados[0].autorizada is True
        assert resultado.resultados[0].protocolo == PROTOCOLO

    def test_105_nao_altera_nada(self) -> None:
        resultado = interpretar_retorno(retorno(cstat="105", chaves=()))
        assert resultado.em_processamento is True
        assert resultado.resultados == ()

    def test_106_recibo_inexistente(self) -> None:
        resultado = interpretar_retorno(retorno(cstat="106", chaves=()))
        assert resultado.recibo_inexistente is True
        assert resultado.processado is False

    def test_resposta_malformada_recusa(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="mal formada"):
            interpretar_retorno(b"<retConsReciNFe")

    def test_doctype_recusado(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="DOCTYPE"):
            interpretar_retorno(b'<?xml version="1.0"?><!DOCTYPE x><retConsReciNFe/>')

    def test_resposta_nao_e_retconsrecinfe(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="retConsReciNFe"):
            interpretar_retorno(b'<?xml version="1.0"?><outra/>')


async def _documento(sessao, tenant_id: uuid.UUID, *, chave: str) -> FiscalDocument:
    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento="nfe",
        ambiente="homologacao",
        chave=chave,
        numero="1",
        serie="1",
        codigo_status="105",
        xml_assinado=f'<?xml version="1.0"?><NFe xmlns="http://www.portalfiscal.inf.br/nfe"><infNFe Id="NFe{chave}"/></NFe>',
    )
    sessao.add(documento)
    await sessao.commit()
    return documento


async def test_aplicar_recibo_persiste_autorizacao_verificada(
    sessao_db, tenant_id: uuid.UUID, monkeypatch
) -> None:
    documento = await _documento(sessao_db, tenant_id, chave=CHAVE)
    protocolo_xml = (
        b'<protNFe xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00">'
        b"<infProt><tpAmb>2</tpAmb><chNFe>"
        + CHAVE.encode()
        + b"</chNFe><nProt>"
        + PROTOCOLO.encode()
        + b"</nProt><cStat>100</cStat><xMotivo>Autorizado</xMotivo></infProt></protNFe>"
    )

    def verifica_local(candidato: bytes, **_kwargs: object) -> NfeProcVerificado:
        return NfeProcVerificado(
            chave=CHAVE,
            tp_amb="2",
            protocolo=PROTOCOLO,
            cstat="100",
            digest_value="",
            xml_original=candidato,
        )

    monkeypatch.setattr(reconciliacao, "verificar_nfeproc", verifica_local)
    resultado = ResultadoRecibo(
        recibo=RECIBO,
        cstat="104",
        motivo="Lote processado",
        resultados=(
            ResultadoPorChave(
                chave=CHAVE,
                cstat="100",
                motivo="Autorizado",
                protocolo=PROTOCOLO,
                protocolo_xml=protocolo_xml,
            ),
        ),
    )

    atualizados = await reconciliacao.aplicar_recibo(
        sessao_db, tenant_id=tenant_id, resultado=resultado
    )

    assert atualizados == [documento.id]
    atualizado = await sessao_db.get(FiscalDocument, documento.id)
    await sessao_db.refresh(atualizado)
    assert atualizado.codigo_status == "AUTORIZADA"
    assert atualizado.protocolo == PROTOCOLO
    assert atualizado.xml_autorizado is not None
    assert b"nfeProc" in atualizado.xml_autorizado.encode()


class TestRota:
    @pytest.fixture(autouse=True)
    def limpo(self):
        from app.core.metrics import registro as metricas
        from app.core.resiliencia import registro_padrao

        metricas.limpar()
        registro_padrao.resetar()
        yield
        metricas.limpar()
        registro_padrao.resetar()

    async def _endpoint(self, sessao_db) -> None:
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

        sessao_db.add(
            WebserviceSefaz(
                uf="GO",
                ambiente="2",
                servico=ServicoSefaz.NFE_RET_AUTORIZACAO,
                url="https://homologacao.sefaz.invalida/nfe/ret",
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            )
        )
        await sessao_db.commit()

    async def test_104_aplica_autorizacao_no_documento(
        self, cliente, tenant_pronto, app_teste, sessao_db, monkeypatch
    ) -> None:
        tenant_uuid = uuid.UUID(tenant_pronto["tenant"]["id"])
        documento = await _documento(sessao_db, tenant_uuid, chave=CHAVE)
        await self._endpoint(sessao_db)

        def verifica_local(candidato: bytes, **_kwargs: object) -> NfeProcVerificado:
            return NfeProcVerificado(
                chave=CHAVE,
                tp_amb="2",
                protocolo=PROTOCOLO,
                cstat="100",
                digest_value="",
                xml_original=candidato,
            )

        monkeypatch.setattr(reconciliacao, "verificar_nfeproc", verifica_local)

        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
            retorno()
        )
        try:
            resposta = await cliente.post(
                f"/v1/nfe/recibos/{RECIBO}?uf=GO", headers=tenant_pronto["cabecalho"]
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["processado"] is True
        assert corpo["autorizadas"] == 1
        assert corpo["documentos_atualizados"] == 1

        atualizado = await sessao_db.get(FiscalDocument, documento.id)
        await sessao_db.refresh(atualizado)
        assert atualizado.codigo_status == "AUTORIZADA"
        assert atualizado.protocolo == PROTOCOLO
        assert atualizado.xml_autorizado is not None

    async def test_105_nao_altera_documento(
        self, cliente, tenant_pronto, app_teste, sessao_db
    ) -> None:
        tenant_uuid = uuid.UUID(tenant_pronto["tenant"]["id"])
        documento = await _documento(sessao_db, tenant_uuid, chave=CHAVE)
        await self._endpoint(sessao_db)

        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
            retorno(cstat="105", chaves=())
        )
        try:
            resposta = await cliente.post(
                f"/v1/nfe/recibos/{RECIBO}?uf=GO", headers=tenant_pronto["cabecalho"]
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        assert resposta.status_code == 200
        assert resposta.json()["em_processamento"] is True
        assert resposta.json()["documentos_atualizados"] == 0

        atualizado = await sessao_db.get(FiscalDocument, documento.id)
        await sessao_db.refresh(atualizado)
        assert atualizado.codigo_status == "105"

    async def test_chave_de_outro_emitente_e_ignorada(
        self, cliente, tenant_pronto, app_teste, sessao_db
    ) -> None:
        """Retorno de lote pode trazer chave alheia; ela não pode virar documento nosso."""
        tenant_uuid = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_uuid, chave=CHAVE)
        await self._endpoint(sessao_db)

        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
            retorno(chaves=((CHAVE, "100"), (OUTRA_CHAVE, "100")))
        )
        try:
            resposta = await cliente.post(
                f"/v1/nfe/recibos/{RECIBO}?uf=GO", headers=tenant_pronto["cabecalho"]
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        assert resposta.status_code == 200
        assert resposta.json()["documentos_atualizados"] == 0
        alheio = await sessao_db.scalar(
            select(FiscalDocument).where(FiscalDocument.chave == OUTRA_CHAVE)
        )
        assert alheio is None

    async def test_grava_auditoria(self, cliente, tenant_pronto, app_teste, sessao_db) -> None:
        tenant_uuid = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_uuid, chave=CHAVE)
        await self._endpoint(sessao_db)

        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
            retorno()
        )
        try:
            await cliente.post(
                f"/v1/nfe/recibos/{RECIBO}?uf=GO", headers=tenant_pronto["cabecalho"]
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        evento = await sessao_db.scalar(
            select(AuditoriaEvento).where(
                AuditoriaEvento.tenant_id == tenant_uuid,
                AuditoriaEvento.acao == "nfe.consultar_recibo",
            )
        )
        assert evento is not None
        assert evento.recurso_id == RECIBO

    async def test_recibo_malformado_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/nfe/recibos/abc?uf=GO", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422

    async def test_uf_sem_endpoint_501(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            f"/v1/nfe/recibos/{RECIBO}?uf=SP", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 501
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"

    async def test_timeout_504(self, cliente, tenant_pronto, app_teste, sessao_db) -> None:
        await self._endpoint(sessao_db)

        class Demora:
            async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
                raise TimeoutError("sem resposta")

        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: Demora()
        try:
            resposta = await cliente.post(
                f"/v1/nfe/recibos/{RECIBO}?uf=GO", headers=tenant_pronto["cabecalho"]
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        assert resposta.status_code == 504
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"

    async def test_retorno_fora_do_leiaute_devolve_504(
        self, cliente, tenant_pronto, app_teste, sessao_db
    ) -> None:
        """Resposta corrompida do autorizador é falha transitória do serviço, não 500 nem 200."""
        await self._endpoint(sessao_db)
        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
            b'<?xml version="1.0"?><retConsReciNFe xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00"><lixo/>'
            b"</retConsReciNFe>"
        )
        try:
            resposta = await cliente.post(
                f"/v1/nfe/recibos/{RECIBO}?uf=GO", headers=tenant_pronto["cabecalho"]
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        assert resposta.status_code == 504
        assert "leiaute" in resposta.json()["detail"]

    async def test_104_sem_autorizada_nao_conta_autorizacao(
        self, cliente, tenant_pronto, app_teste, sessao_db
    ) -> None:
        """Lote processado com todas rejeitadas: processado sim, autorizada não."""
        tenant_uuid = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_uuid, chave=CHAVE)
        await self._endpoint(sessao_db)

        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
            retorno(chaves=((CHAVE, "539"),))
        )
        try:
            resposta = await cliente.post(
                f"/v1/nfe/recibos/{RECIBO}?uf=GO", headers=tenant_pronto["cabecalho"]
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        assert resposta.status_code == 200
        assert resposta.json()["processado"] is True
        assert resposta.json()["autorizadas"] == 0
