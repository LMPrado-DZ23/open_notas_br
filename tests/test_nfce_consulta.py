"""Consulta e reconciliação da NFC-e modelo 65, sempre com transporte sintético."""

from __future__ import annotations

import uuid

import pytest
from app.api.v1 import nfe_emissao
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe import reconciliacao
from app.nfe.consulta import modelo_da_chave
from app.nfe.nfeproc_verificacao import NfeProcVerificado
from app.nfe.validacao import ErroValidacaoNFe
from sqlalchemy import select

from tests.apoio_origem import ORIGEM

CHAVE_NFCE = "5" * 20 + "65" + "5" * 22
CHAVE_NFCE_OUTRA = "6" * 20 + "65" + "6" * 22
CHAVE_NFE = "5" * 44
CHAVE_NFE_OUTRA = "6" * 44
PROTOCOLO = "135260000000099"


def resposta_situacao(
    *,
    cstat: str,
    motivo: str = "Situacao",
    chave: str = CHAVE_NFCE,
    protocolo: str | None = PROTOCOLO,
    chave_protocolo: str | None = None,
) -> bytes:
    ns = "http://www.portalfiscal.inf.br/nfe"
    dentro = f"<chNFe>{chave}</chNFe>"
    if protocolo:
        chave_protocolo = chave_protocolo or chave
        dentro += (
            f'<protNFe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
            f"<chNFe>{chave_protocolo}</chNFe><dhRecbto>2026-12-02T10:00:00-03:00</dhRecbto>"
            f"<nProt>{protocolo}</nProt><digVal>YWJjZA==</digVal><cStat>{cstat}</cStat>"
            f"<xMotivo>{motivo}</xMotivo></infProt></protNFe>"
        )
    return (
        f'<?xml version="1.0" encoding="utf-8"?><retConsSitNFe '
        f'xmlns="{ns}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo><cUF>52</cUF>"
        f"<dhRecbto>2026-12-02T10:00:00-03:00</dhRecbto>{dentro}</retConsSitNFe>"
    ).encode()


def _verificacao_proc_local(
    xml: bytes, *, chave_esperada: str, tp_amb_esperado: str
) -> NfeProcVerificado:
    """Fixture de fronteira: a verificação criptográfica tem suíte própria."""
    return NfeProcVerificado(
        chave=chave_esperada,
        tp_amb=tp_amb_esperado,
        protocolo=PROTOCOLO,
        cstat="100",
        digest_value="YWJjZA==",
        xml_original=xml,
    )


class TransporteResposta:
    def __init__(self, corpo: bytes) -> None:
        self.corpo = corpo
        self.chamadas = 0

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.chamadas += 1
        limpo = self.corpo
        if limpo.startswith(b"<?xml"):
            limpo = limpo[limpo.index(b"?>") + 2 :].lstrip()
        return (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            + limpo
            + b"</soap:Body></soap:Envelope>"
        )


async def documento_nfce(sessao, tenant_id: uuid.UUID, *, chave: str = CHAVE_NFCE):
    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=TipoDocumento.NFCE,
        ambiente="homologacao",
        chave=chave,
        numero="1",
        serie="1",
        codigo_status="SEM_CONF",
        xml_assinado=(
            f'<NFe xmlns="http://www.portalfiscal.inf.br/nfe"><infNFe Id="NFe{chave}"/></NFe>'
        ),
    )
    sessao.add(documento)
    await sessao.commit()
    return documento


async def endpoint_nfce(sessao) -> None:
    sessao.add(
        WebserviceSefaz(
            uf="GO",
            modelo="65",
            ambiente="2",
            servico=ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
            url="https://homologacao.sefaz.invalida/nfce/consulta",
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao.commit()


async def endpoint_nfe(sessao) -> None:
    sessao.add(
        WebserviceSefaz(
            uf="GO",
            modelo="55",
            ambiente="2",
            servico=ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
            url="https://homologacao.sefaz.invalida/nfe/consulta",
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao.commit()


async def documento_nfe(sessao, tenant_id: uuid.UUID):
    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=TipoDocumento.NFE,
        ambiente="homologacao",
        chave=CHAVE_NFE,
        numero="1",
        serie="1",
        codigo_status="SEM_CONF",
        xml_assinado=(
            f'<NFe xmlns="http://www.portalfiscal.inf.br/nfe"><infNFe Id="NFe{CHAVE_NFE}"/></NFe>'
        ),
    )
    sessao.add(documento)
    await sessao.commit()
    return documento


def test_modelo_da_chave_extrai_65_e_recusa_formato_invalido() -> None:
    assert modelo_da_chave(CHAVE_NFCE) == "65"
    with pytest.raises(ErroValidacaoNFe, match="44 dígitos"):
        modelo_da_chave("65")


async def test_reconciliar_nfce_autoriza_com_protocolo(sessao_db, tenant_id, monkeypatch) -> None:
    monkeypatch.setattr(reconciliacao, "verificar_nfeproc", _verificacao_proc_local)
    documento = await documento_nfce(sessao_db, tenant_id)
    transporte = TransporteResposta(resposta_situacao(cstat="100"))

    resultado = await reconciliacao.reconciliar(
        sessao_db,
        tenant_id=tenant_id,
        chave=CHAVE_NFCE,
        transporte=transporte,
        url="https://homologacao.sefaz.invalida/nfce/consulta",
        modelo_esperado="65",
        ambiente="2",
        origem=ORIGEM,
    )

    assert resultado.autorizada is True
    assert resultado.protocolo == PROTOCOLO
    atualizado = await sessao_db.get(FiscalDocument, documento.id)
    await sessao_db.refresh(atualizado)
    assert atualizado.codigo_status == "AUTORIZADA"
    assert atualizado.tipo_documento is TipoDocumento.NFCE


@pytest.mark.parametrize(
    ("cstat", "gravado"),
    # 105 (lote em processamento) não decide nada: o `SEM_CONF` fica, e a nota ainda pode estar autorizada.
    [("217", "NAO_CONSTA"), ("105", "SEM_CONF")],
)
async def test_reconciliar_nfce_preserva_desfecho_sem_autorizar(
    sessao_db, tenant_id, cstat: str, gravado: str
) -> None:
    documento = await documento_nfce(sessao_db, tenant_id)
    resultado = await reconciliacao.reconciliar(
        sessao_db,
        tenant_id=tenant_id,
        chave=CHAVE_NFCE,
        transporte=TransporteResposta(resposta_situacao(cstat=cstat, protocolo=None)),
        url="https://homologacao.sefaz.invalida/nfce/consulta",
        modelo_esperado="65",
        ambiente="2",
        origem=ORIGEM,
    )

    assert resultado.autorizada is False
    atualizado = await sessao_db.get(FiscalDocument, documento.id)
    await sessao_db.refresh(atualizado)
    assert resultado.cstat == cstat
    assert atualizado.codigo_status == gravado


async def test_reconciliar_nfce_chave_de_outro_tenant_e_tipo_isolada(sessao_db, tenant_id) -> None:
    await documento_nfce(sessao_db, tenant_id)
    with pytest.raises(reconciliacao.DocumentoNaoEncontrado):
        await reconciliacao.reconciliar(
            sessao_db,
            tenant_id=uuid.uuid4(),
            chave=CHAVE_NFCE,
            transporte=TransporteResposta(resposta_situacao(cstat="217", protocolo=None)),
            url="https://homologacao.sefaz.invalida/nfce/consulta",
            modelo_esperado="65",
            ambiente="2",
            origem=ORIGEM,
        )

    documento = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.tenant_id == tenant_id)
    )
    documento.tipo_documento = TipoDocumento.NFE
    await sessao_db.commit()
    with pytest.raises(reconciliacao.DocumentoNaoEncontrado):
        await reconciliacao.reconciliar(
            sessao_db,
            tenant_id=tenant_id,
            chave=CHAVE_NFCE,
            transporte=TransporteResposta(resposta_situacao(cstat="217", protocolo=None)),
            url="https://homologacao.sefaz.invalida/nfce/consulta",
            modelo_esperado="65",
            ambiente="2",
            origem=ORIGEM,
        )


async def test_reconciliar_nfce_recusa_modelo_esperado_desconhecido(sessao_db, tenant_id) -> None:
    chave_desconhecida = "5" * 20 + "99" + "5" * 22
    with pytest.raises(ValueError, match="modelo fiscal"):
        await reconciliacao.reconciliar(
            sessao_db,
            tenant_id=tenant_id,
            chave=chave_desconhecida,
            transporte=TransporteResposta(resposta_situacao(cstat="217", protocolo=None)),
            url="https://homologacao.sefaz.invalida/nfce/consulta",
            modelo_esperado="99",
            ambiente="2",
            origem=ORIGEM,
        )


async def test_reconciliar_nfce_recusa_protocolo_de_outra_chave(sessao_db, tenant_id) -> None:
    await documento_nfce(sessao_db, tenant_id)
    with pytest.raises(ValueError, match="protocolo"):
        await reconciliacao.reconciliar(
            sessao_db,
            tenant_id=tenant_id,
            chave=CHAVE_NFCE,
            transporte=TransporteResposta(
                resposta_situacao(cstat="100", chave_protocolo=CHAVE_NFCE_OUTRA)
            ),
            url="https://homologacao.sefaz.invalida/nfce/consulta",
            modelo_esperado="65",
            ambiente="2",
            origem=ORIGEM,
        )


async def test_rota_nfce_situacao_usa_endpoint_65(
    cliente, tenant_pronto, app_teste, sessao_db
) -> None:
    await endpoint_nfce(sessao_db)
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
        resposta_situacao(cstat="100")
    )
    try:
        resposta = await cliente.get(
            f"/v1/nfce/{CHAVE_NFCE}/situacao?uf=GO",
            headers=tenant_pronto["cabecalho"],
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["protocolo"] == PROTOCOLO


async def test_rota_nfce_reconcilia_e_audita(
    cliente, tenant_pronto, app_teste, sessao_db, monkeypatch
) -> None:
    monkeypatch.setattr(reconciliacao, "verificar_nfeproc", _verificacao_proc_local)
    tenant_uuid = uuid.UUID(tenant_pronto["tenant"]["id"])
    await documento_nfce(sessao_db, tenant_uuid)
    await endpoint_nfce(sessao_db)
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
        resposta_situacao(cstat="100")
    )
    try:
        resposta = await cliente.post(
            f"/v1/nfce/{CHAVE_NFCE}/reconciliar?uf=GO",
            headers=tenant_pronto["cabecalho"],
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["documento_autorizado"] is True
    evento = await sessao_db.scalar(
        select(AuditoriaEvento).where(
            AuditoriaEvento.tenant_id == tenant_uuid,
            AuditoriaEvento.acao == "nfce.reconciliar",
        )
    )
    assert evento is not None


async def test_rota_nfce_recusa_chave_modelo_55_sem_transportar(cliente, tenant_pronto) -> None:
    chave_nfe = "5" * 44
    resposta = await cliente.get(
        f"/v1/nfce/{chave_nfe}/situacao?uf=GO",
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_rota_nfce_resposta_de_outra_chave_e_recusada(
    cliente, tenant_pronto, app_teste, sessao_db
) -> None:
    await endpoint_nfce(sessao_db)
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
        resposta_situacao(cstat="100", chave=CHAVE_NFCE_OUTRA)
    )
    try:
        resposta = await cliente.get(
            f"/v1/nfce/{CHAVE_NFCE}/situacao?uf=GO",
            headers=tenant_pronto["cabecalho"],
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_rota_nfce_sem_endpoint_devolve_501(cliente, tenant_pronto) -> None:
    resposta = await cliente.get(
        f"/v1/nfce/{CHAVE_NFCE}/situacao?uf=SP",
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 501
    assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"


async def test_rota_nfce_reconciliar_documento_inexistente_devolve_404(
    cliente, tenant_pronto, app_teste, sessao_db
) -> None:
    await endpoint_nfce(sessao_db)
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
        resposta_situacao(cstat="217", protocolo=None)
    )
    try:
        resposta = await cliente.post(
            f"/v1/nfce/{CHAVE_NFCE}/reconciliar?uf=GO",
            headers=tenant_pronto["cabecalho"],
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

    assert resposta.status_code == 404
    assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"


async def test_rota_nfce_reconciliar_protocolo_de_outra_chave_devolve_422(
    cliente, tenant_pronto, app_teste, sessao_db
) -> None:
    await documento_nfce(sessao_db, uuid.UUID(tenant_pronto["tenant"]["id"]))
    await endpoint_nfce(sessao_db)
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
        resposta_situacao(cstat="100", chave_protocolo=CHAVE_NFCE_OUTRA)
    )
    try:
        resposta = await cliente.post(
            f"/v1/nfce/{CHAVE_NFCE}/reconciliar?uf=GO",
            headers=tenant_pronto["cabecalho"],
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_rota_nfe_reconciliar_protocolo_de_outra_chave_devolve_422(
    cliente, tenant_pronto, app_teste, sessao_db
) -> None:
    await documento_nfe(sessao_db, uuid.UUID(tenant_pronto["tenant"]["id"]))
    await endpoint_nfe(sessao_db)
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
        resposta_situacao(cstat="100", chave=CHAVE_NFE, chave_protocolo=CHAVE_NFE_OUTRA)
    )
    try:
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE_NFE}/reconciliar?uf=GO",
            headers=tenant_pronto["cabecalho"],
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_rota_nfe_reconciliar_resposta_de_outra_chave_devolve_422(
    cliente, tenant_pronto, app_teste, sessao_db
) -> None:
    await documento_nfe(sessao_db, uuid.UUID(tenant_pronto["tenant"]["id"]))
    await endpoint_nfe(sessao_db)
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: TransporteResposta(
        resposta_situacao(cstat="100", chave=CHAVE_NFE_OUTRA)
    )
    try:
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE_NFE}/reconciliar?uf=GO",
            headers=tenant_pronto["cabecalho"],
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"


@pytest.fixture(autouse=True)
def limpa_resiliencia():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.mark.parametrize(("modo", "status"), [("fault", 502), ("queda", 504), ("html", 504)])
async def test_rota_nfce_reconciliar_com_o_autorizador_falhando_nao_e_500(
    modo, status, cliente, tenant_pronto, app_teste, sessao_db
) -> None:
    """O `reconciliar` da NFC-e, saída do passo 6 do guia do PDV, é consulta: Fault 502 retentável, queda e HTML 504
    com `pode_ter_sido_processada` falso (antes, 500)."""
    from tests.test_nfe_consulta import _Falha

    await documento_nfce(sessao_db, uuid.UUID(tenant_pronto["tenant"]["id"]))
    await endpoint_nfce(sessao_db)
    registro_padrao.resetar()
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: _Falha(modo)
    try:
        resposta = await cliente.post(
            f"/v1/nfce/{CHAVE_NFCE}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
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
