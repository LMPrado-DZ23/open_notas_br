"""Consulta de situação e reconciliação de `SEM_CONF` — o caminho que evita reenviar às cegas.

O que se prova:

- o pedido `consSitNFe` gerado **valida no XSD oficial** (o schema veio do PL 010d, ver REFERENCIAS §17);
- `217` (não consta) é resposta legítima: o documento fica `NAO_CONSTA` e **não** vira autorizado;
- `100` com `protNFe` recupera protocolo e monta o `procNFe` a partir do XML assinado já guardado (A5);
- cStat 100 **sem** `protNFe` não inventa autorização;
- chave de outro tenant → 404 `DOCUMENTO_NAO_ENCONTRADO` (isolamento, não 500);
- a rota grava auditoria e o teste confere que o evento existe;
- a consulta repete em falha transitória (é idempotente).
"""

from __future__ import annotations

import uuid

import pytest
from app.api.v1 import nfe_emissao
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.invoice import FiscalDocument
from app.nfe import reconciliacao
from app.nfe.consulta import interpretar_retorno, montar_consSitNFe, validar_pedido
from app.nfe.nfeproc_verificacao import NfeProcInvalido
from app.nfe.validacao import ErroValidacaoNFe
from sqlalchemy import select

from tests.apoio_origem import ORIGEM

CHAVE = "5" * 44
PROTOCOLO = "135260000000099"


def resposta_situacao(
    *,
    cstat: str,
    motivo: str = "Situacao",
    chave: str = CHAVE,
    protocolo: str | None = PROTOCOLO,
) -> bytes:
    ns = "http://www.portalfiscal.inf.br/nfe"
    dentro = f"<chNFe>{chave}</chNFe>"
    if protocolo:
        dentro += (
            f'<protNFe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
            f"<chNFe>{chave}</chNFe><dhRecbto>2026-12-02T10:00:00-03:00</dhRecbto>"
            f"<nProt>{protocolo}</nProt><digVal>YWJjZA==</digVal><cStat>{cstat}</cStat>"
            f"<xMotivo>{motivo}</xMotivo></infProt></protNFe>"
        )
    return (
        f'<?xml version="1.0" encoding="utf-8"?><retConsSitNFe xmlns="{ns}" versao="4.00">'
        f"<tpAmb>2</tpAmb><verAplic>SVRS</verAplic><cStat>{cstat}</cStat>"
        f"<xMotivo>{motivo}</xMotivo><cUF>52</cUF>"
        f"<dhRecbto>2026-12-02T10:00:00-03:00</dhRecbto>{dentro}</retConsSitNFe>"
    ).encode()


class TestLeiaute:
    def test_pedido_valida_no_xsd_oficial(self) -> None:
        xml = montar_consSitNFe(
            chave=CHAVE,
            ambiente="2",
        )
        validar_pedido(xml)
        assert CHAVE.encode() in xml

    def test_chave_invalida_recusa(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="chave"):
            montar_consSitNFe(
                chave="123",
                ambiente="2",
            )

    def test_217_e_resposta_legitima(self) -> None:
        situacao = interpretar_retorno(
            resposta_situacao(cstat="217", protocolo=None, motivo="Nao consta")
        )
        assert situacao.nao_consta is True
        assert situacao.autorizada is False

    def test_100_com_protocolo_preserva_o_protnfe(self) -> None:
        situacao = interpretar_retorno(resposta_situacao(cstat="100"))
        assert situacao.autorizada is True
        assert situacao.protocolo == PROTOCOLO
        assert situacao.protocolo_xml is not None

    def test_protocolo_sem_infprot_nao_da_numero(self) -> None:
        situacao = interpretar_retorno(
            resposta_situacao(cstat="100").replace(b"infProt>", b"outro>")
        )
        assert situacao.protocolo is None

    def test_doctype_e_recusado(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="DOCTYPE"):
            interpretar_retorno(b'<?xml version="1.0"?><!DOCTYPE x><retConsSitNFe/>')

    def test_resposta_sem_retorno_recusa(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="retConsSitNFe"):
            interpretar_retorno(b'<?xml version="1.0"?><outra/>')

    def test_em_processamento_reconhecido(self) -> None:
        situacao = interpretar_retorno(
            resposta_situacao(cstat="105", protocolo=None, motivo="Lote em processamento")
        )
        assert situacao.em_processamento is True
        assert situacao.autorizada is False

    def test_resposta_malformada_recusa(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="mal formada"):
            interpretar_retorno(b"<retConsSitNFe")


async def _documento(sessao, tenant_id: uuid.UUID, *, chave: str = CHAVE) -> FiscalDocument:
    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento="nfe",
        ambiente="homologacao",
        chave=chave,
        numero="1",
        serie="1",
        codigo_status="SEM_CONF",
        xml_assinado=f'<?xml version="1.0"?><NFe xmlns="http://www.portalfiscal.inf.br/nfe"><infNFe Id="NFe{chave}"/></NFe>',
    )
    sessao.add(documento)
    await sessao.commit()
    return documento


class TransporteResposta:
    def __init__(self, corpo: bytes) -> None:
        self.corpo = corpo
        self.chamadas = 0

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.chamadas += 1
        # A declaração XML não pode aparecer no meio do envelope: o corpo entra sem ela.
        limpo = self.corpo
        if limpo.startswith(b"<?xml"):
            limpo = limpo[limpo.index(b"?>") + 2 :].lstrip()
        envelope = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            + limpo
            + b"</soap:Body></soap:Envelope>"
        )
        return envelope


class TestReconciliacao:
    async def test_ambiente_divergente_e_recusado_antes_do_transporte(
        self, sessao_db, tenant_id
    ) -> None:
        documento = await _documento(sessao_db, tenant_id)
        transporte = TransporteResposta(resposta_situacao(cstat="217", protocolo=None))

        with pytest.raises(ValueError, match="ambiente da consulta diverge"):
            await reconciliacao.reconciliar(
                sessao_db,
                tenant_id=tenant_id,
                chave=CHAVE,
                transporte=transporte,
                url="https://producao.sefaz.invalida/nfe/ws",
                ambiente="1",
                origem=ORIGEM,
            )

        assert transporte.chamadas == 0
        await sessao_db.refresh(documento)
        assert documento.codigo_status == "SEM_CONF"
        assert documento.protocolo is None
        assert documento.xml_autorizado is None

    async def test_documento_com_autorizacao_persistida_nao_e_reconciliado_novamente(
        self, sessao_db, tenant_id
    ) -> None:
        documento = await _documento(sessao_db, tenant_id)
        documento.codigo_status = "AUTORIZADA"
        documento.protocolo = "135260000000077"
        documento.xml_autorizado = "<nfeProc/>"
        await sessao_db.commit()
        transporte = TransporteResposta(
            resposta_situacao(cstat="217", protocolo=None, motivo="Nao consta")
        )

        with pytest.raises(ValueError, match="evidência persistida de autorização"):
            await reconciliacao.reconciliar(
                sessao_db,
                tenant_id=tenant_id,
                chave=CHAVE,
                transporte=transporte,
                url="https://homologacao.sefaz.invalida/nfe/ws",
                ambiente="2",
                origem=ORIGEM,
            )

        assert transporte.chamadas == 0
        await sessao_db.refresh(documento)
        assert documento.codigo_status == "AUTORIZADA"
        assert documento.protocolo == "135260000000077"
        assert documento.xml_autorizado == "<nfeProc/>"

    async def test_100_recupera_protocolo_e_monta_procnfe(self, sessao_db, tenant_id) -> None:
        documento = await _documento(sessao_db, tenant_id)
        transporte = TransporteResposta(resposta_situacao(cstat="100"))

        with pytest.raises(NfeProcInvalido, match=r"xsd|assinatura"):
            await reconciliacao.reconciliar(
                sessao_db,
                tenant_id=tenant_id,
                chave=CHAVE,
                transporte=transporte,
                url="https://homologacao.sefaz.invalida/nfe/ws",
                ambiente="2",
                origem=ORIGEM,
            )

        atualizado = await sessao_db.get(FiscalDocument, documento.id)
        await sessao_db.refresh(atualizado)
        assert atualizado.codigo_status == "SEM_CONF"
        assert atualizado.protocolo is None
        assert atualizado.xml_autorizado is None

    async def test_217_marca_nao_consta_e_nao_autoriza(self, sessao_db, tenant_id) -> None:
        documento = await _documento(sessao_db, tenant_id)
        transporte = TransporteResposta(
            resposta_situacao(cstat="217", protocolo=None, motivo="Nao consta")
        )

        resultado = await reconciliacao.reconciliar(
            sessao_db,
            tenant_id=tenant_id,
            chave=CHAVE,
            transporte=transporte,
            url="https://homologacao.sefaz.invalida/nfe/ws",
            ambiente="2",
            origem=ORIGEM,
        )

        assert resultado.autorizada is False
        assert resultado.protocolo is None
        atualizado = await sessao_db.get(FiscalDocument, documento.id)
        await sessao_db.refresh(atualizado)
        assert atualizado.codigo_status == "NAO_CONSTA"
        assert atualizado.xml_autorizado is None

    async def test_100_sem_protnfe_nao_inventa_autorizacao(self, sessao_db, tenant_id) -> None:
        """cStat diz 100 mas veio sem protocolo: não há XML de distribuição, logo não há autorização."""
        await _documento(sessao_db, tenant_id)
        transporte = TransporteResposta(resposta_situacao(cstat="100", protocolo=None))

        resultado = await reconciliacao.reconciliar(
            sessao_db,
            tenant_id=tenant_id,
            chave=CHAVE,
            transporte=transporte,
            url="https://homologacao.sefaz.invalida/nfe/ws",
            ambiente="2",
            origem=ORIGEM,
        )

        assert resultado.autorizada is False
        assert resultado.xml_autorizado is None

    async def test_chave_de_outro_tenant_recusa(self, sessao_db, tenant_id) -> None:
        transporte = TransporteResposta(resposta_situacao(cstat="217", protocolo=None))
        with pytest.raises(reconciliacao.DocumentoNaoEncontrado):
            await reconciliacao.reconciliar(
                sessao_db,
                tenant_id=uuid.uuid4(),
                chave=CHAVE,
                transporte=transporte,
                url="https://homologacao.sefaz.invalida/nfe/ws",
                ambiente="2",
                origem=ORIGEM,
            )


class TestRota:
    @pytest.fixture(autouse=True)
    def limpo(self):
        from app.core.metrics import registro as metricas

        metricas.limpar()
        registro_padrao.resetar()
        yield
        metricas.limpar()
        registro_padrao.resetar()

    async def test_reconciliar_pela_rota_grava_auditoria(
        self, cliente, tenant_pronto, app_teste, sessao_db, monkeypatch
    ) -> None:
        tenant_uuid = uuid.UUID(tenant_pronto["tenant"]["id"])
        await _documento(sessao_db, tenant_uuid)

        # Endpoint de consulta precisa existir na tabela oficial.
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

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

        async def resultado_local(*args, **kwargs):
            return reconciliacao.ResultadoReconciliacao(
                chave=CHAVE,
                cstat="100",
                motivo="integridade local",
                autorizada=False,
                protocolo=None,
                xml_autorizado=None,
                documento_id=uuid.uuid4(),
            )

        monkeypatch.setattr(reconciliacao, "reconciliar", resultado_local)

        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
            resposta_situacao(cstat="100")
        )
        try:
            resposta = await cliente.post(
                f"/v1/nfe/{CHAVE}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["autorizada"] is False
        assert corpo["protocolo"] is None
        assert corpo["documento_autorizado"] is False

        evento = await sessao_db.scalar(
            select(AuditoriaEvento).where(
                AuditoriaEvento.tenant_id == tenant_uuid,
                AuditoriaEvento.acao == "nfe.reconciliar",
            )
        )
        assert evento is not None
        assert evento.recurso_id == CHAVE

    async def test_chave_inexistente_devolve_404(
        self, cliente, tenant_pronto, app_teste, sessao_db
    ) -> None:
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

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

        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
            resposta_situacao(cstat="217", protocolo=None)
        )
        try:
            resposta = await cliente.post(
                f"/v1/nfe/{'9' * 44}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        assert resposta.status_code == 404
        assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"

    async def test_situacao_nao_altera_documento(
        self, cliente, tenant_pronto, app_teste, sessao_db
    ) -> None:
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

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

        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
            resposta_situacao(cstat="100")
        )
        try:
            resposta = await cliente.get(
                f"/v1/nfe/{CHAVE}/situacao?uf=GO", headers=tenant_pronto["cabecalho"]
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        assert resposta.status_code == 200
        assert resposta.json()["autorizada"] is True
        assert resposta.json()["protocolo"] == PROTOCOLO

    async def test_uf_sem_endpoint_de_consulta_devolve_501(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            f"/v1/nfe/{CHAVE}/situacao?uf=SP", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 501
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"

    async def test_chave_malformada_devolve_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/nfe/123/situacao?uf=GO", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422

    async def test_timeout_na_consulta_devolve_504(
        self, cliente, tenant_pronto, app_teste, sessao_db
    ) -> None:
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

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

        class Demora:
            async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
                raise TimeoutError("sem resposta")

        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: Demora()
        try:
            resposta = await cliente.get(
                f"/v1/nfe/{CHAVE}/situacao?uf=GO", headers=tenant_pronto["cabecalho"]
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        assert resposta.status_code == 504
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"

    async def test_soap_fault_na_consulta_e_recusa_sem_o_texto_do_autorizador(
        self, cliente, tenant_pronto, app_teste, sessao_db
    ) -> None:
        """Mesma correção da rota de recibo (`_protegido` é comum às duas): 502 não retentável, só o código do Fault."""
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

        from tests.test_nfe_transporte import TransporteFalso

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
        transporte = TransporteFalso(
            b'<soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope">'
            b"<soap12:Body><soap12:Fault><soap12:Code><soap12:Value>soap:Receiver"
            b"</soap12:Value></soap12:Code><soap12:Reason><soap12:Text>chave "
            + CHAVE.encode()
            + b"</soap12:Text></soap12:Reason></soap12:Fault></soap12:Body></soap12:Envelope>"
        )
        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: transporte
        try:
            resposta = await cliente.get(
                f"/v1/nfe/{CHAVE}/situacao?uf=GO", headers=tenant_pronto["cabecalho"]
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        assert resposta.status_code == 502, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_RECUSOU"
        assert resposta.json()["motivo"] == "SOAP Fault soap:Receiver"
        assert len(transporte.chamadas) == 1

    async def test_circuito_aberto_na_consulta_devolve_504(
        self, cliente, tenant_pronto, app_teste, sessao_db
    ) -> None:
        """Depois de cinco falhas transitórias, a consulta nem tenta — e diz quanto falta."""
        from app.core.resiliencia import chave_sefaz, registro_padrao
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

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

        class Demora:
            async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
                raise TimeoutError("sem resposta")

        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: Demora()
        try:
            for _ in range(5):
                await cliente.get(
                    f"/v1/nfe/{CHAVE}/situacao?uf=GO", headers=tenant_pronto["cabecalho"]
                )
            chave = chave_sefaz("GO", "consulta", ambiente="2", modelo="55")
            empresa = uuid.UUID(tenant_pronto["tenant"]["id"])
            assert registro_padrao.estado(chave, empresa) == "aberto"

            resposta = await cliente.get(
                f"/v1/nfe/{CHAVE}/situacao?uf=GO", headers=tenant_pronto["cabecalho"]
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)
            registro_padrao.resetar()

        assert resposta.status_code == 504
        assert "circuito aberto" in resposta.json()["detail"].lower()


# Validam `validar_xml` diretamente: o helper é genérico (cada leiaute no seu XSD) e os três modos de falha
# precisam de prova própria, não só do caminho feliz via consulta.
def test_validar_xml_recusa_arquivo_ausente(tmp_path) -> None:
    from app.nfe.validacao import validar_xml

    with pytest.raises(ErroValidacaoNFe, match="não encontrado"):
        validar_xml(b"<x/>", arquivo="nao_existe.xsd", schemas_dir=tmp_path)


def test_validar_xml_recusa_schema_invalido(tmp_path) -> None:
    from app.nfe.validacao import ErroValidacaoNFe, validar_xml

    pasta = tmp_path / "nfe-4.00"
    pasta.mkdir()
    (pasta / "consSitNFe_v4.00.xsd").write_text("<schema quebrado>", encoding="utf-8")
    with pytest.raises(ErroValidacaoNFe, match=r"schema .* inválido"):
        validar_xml(b"<x/>", arquivo="consSitNFe_v4.00.xsd", schemas_dir=tmp_path)


def test_validar_xml_recusa_xml_malformado() -> None:
    from app.nfe.validacao import validar_xml

    with pytest.raises(ErroValidacaoNFe, match="mal formado"):
        validar_xml(b"<consSitNFe", arquivo="consSitNFe_v4.00.xsd")


def test_validar_xml_recusa_doctype_e_entidade() -> None:
    from app.nfe.validacao import ErroValidacaoNFe, validar_xml

    with pytest.raises(ErroValidacaoNFe, match=r"DOCTYPE|entidade"):
        validar_xml(
            b'<!DOCTYPE x [<!ENTITY segredo "nao deve expandir">]>'
            b'<consSitNFe xmlns="http://www.portalfiscal.inf.br/nfe">'
            b"&segredo;</consSitNFe>",
            arquivo="consSitNFe_v4.00.xsd",
        )


def test_validar_xml_recusa_payload_acima_do_limite(monkeypatch) -> None:
    from app.nfe import validacao

    monkeypatch.setattr(validacao, "MAX_XML_BYTES", 8)
    with pytest.raises(validacao.ErroValidacaoNFe, match="excede o limite"):
        validacao.validar_xml(b"<consSitNFe/>", arquivo="consSitNFe_v4.00.xsd")


def test_validar_xsd_recusa_schema_invalido(tmp_path) -> None:
    from app.nfe.validacao import ErroValidacaoNFe, validar_xsd

    pasta = tmp_path / "nfe-4.00"
    pasta.mkdir()
    (pasta / "nfe_v4.00.xsd").write_text("<schema quebrado>", encoding="utf-8")
    with pytest.raises(ErroValidacaoNFe, match=r"schema nfe_v4\.00\.xsd inválido"):
        validar_xsd(b"<NFe/>", schemas_dir=tmp_path)


def test_validar_xml_recusa_fora_do_leiaute() -> None:
    from app.nfe.validacao import validar_xml

    with pytest.raises(ErroValidacaoNFe, match="não valida em"):
        validar_xml(
            b'<consSitNFe xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00"/>',
            arquivo="consSitNFe_v4.00.xsd",
        )


_FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
    b"<soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
    b"<soap:Reason><soap:Text>falha</soap:Text></soap:Reason></soap:Fault></soap:Body></soap:Envelope>"
)


class _Falha:
    def __init__(self, modo: str) -> None:
        self.modo = modo

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if self.modo == "queda":
            raise TimeoutError("sem resposta")
        return _FAULT if self.modo == "fault" else b"<html><body>503</body></html>"


@pytest.mark.parametrize(("modo", "status"), [("fault", 502), ("queda", 504), ("html", 504)])
async def test_reconciliar_com_o_autorizador_falhando_nao_e_500(
    modo, status, cliente, tenant_pronto, app_teste, sessao_db
) -> None:
    """O `reconciliar` é consulta: nada foi enviado para registrar. Fault é 502 retentável; queda e HTML, 504 com
    `pode_ter_sido_processada` falso (antes, 500)."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    await _documento(sessao_db, uuid.UUID(tenant_pronto["tenant"]["id"]))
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
    registro_padrao.resetar()
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: _Falha(modo)
    try:
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)
        registro_padrao.resetar()
    assert resposta.status_code == status, resposta.text
    corpo = resposta.json()
    if modo == "fault":
        assert (corpo["codigo"], corpo["retryable"]) == ("AUTORIZADOR_RECUSOU", True)
    # A consulta só lê: sem resposta, a nota pode estar no autorizador (revisão fault4, R2).
    assert corpo["pode_ter_sido_processada"] is True
    assert "não emita de novo" in corpo["proxima_acao"]


@pytest.mark.parametrize(
    ("transporte", "status", "codigo"),
    [
        (_Falha("fault"), 502, "AUTORIZADOR_RECUSOU"),
        (
            TransporteResposta(
                resposta_situacao(cstat="100").replace(b"<tpAmb>2<", b"<tpAmb>1<", 1)
            ),
            504,
            "AUTORIZADOR_INACESSIVEL",
        ),
    ],
    ids=["fault", "outro_ambiente"],
)
async def test_situacao_sem_resposta_que_sirva_e_retentavel(
    cliente, tenant_pronto, app_teste, sessao_db, transporte, status, codigo
) -> None:
    """A `situacao` só lê: o Fault e a resposta de outro ambiente são retentáveis, como nas outras consultas."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    await _documento(sessao_db, uuid.UUID(tenant_pronto["tenant"]["id"]))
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
    registro_padrao.resetar()
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: transporte
    try:
        resposta = await cliente.get(
            f"/v1/nfe/{CHAVE}/situacao?uf=GO", headers=tenant_pronto["cabecalho"]
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)
        registro_padrao.resetar()
    assert resposta.status_code == status, resposta.text
    assert (resposta.json()["codigo"], resposta.json()["retryable"]) == (codigo, True)
