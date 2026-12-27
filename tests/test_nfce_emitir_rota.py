"""`POST /v1/nfce/emitir`: API NFC-e com autorizador totalmente simulado."""

from __future__ import annotations

import uuid

from app.api.v1 import nfe_emissao
from app.core.cota_emissao import CotaDeEmissaoExcedida, LimitadorIndisponivel
from app.core.resiliencia import registro_padrao
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from sqlalchemy import select

from tests.nfe_comum import autorizar_enviado, retorno_nfe, tenant_com_escopo
from tests.test_nfe_emissao_servico import PEDIDO


def _pedido_nfce(**extra):
    return {
        **PEDIDO,
        "modelo": "65",
        "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
        "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
        **extra,
    }


async def _endpoint_nfce(sessao_db) -> None:
    sessao_db.add(
        WebserviceSefaz(
            uf="GO",
            modelo="65",
            ambiente="2",
            servico=ServicoSefaz.NFE_AUTORIZACAO,
            url="https://homologacao.sefaz.invalida/nfce/ws",
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao_db.commit()


async def test_emitir_nfce_autoriza_persiste_modelo65(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    await _endpoint_nfce(sessao_db)
    transporte_falso["impl"] = autorizar_enviado

    resposta = await cliente.post(
        "/v1/nfce/emitir",
        json=_pedido_nfce(),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-api-0001"},
    )

    assert resposta.status_code == 201, resposta.text
    corpo = resposta.json()
    assert corpo["autorizada"] is True
    assert corpo["cstat"] == "100"
    assert corpo["protocolo"] == "135260000000001"
    assert corpo["xml_autorizado"] is not None
    documento = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.chave == corpo["chave"])
    )
    assert documento is not None
    assert documento.tipo_documento is TipoDocumento.NFCE
    assert documento.invoice_id is not None
    fatura = await sessao_db.get(Invoice, documento.invoice_id)
    assert fatura is not None
    assert fatura.tipo_documento is TipoDocumento.NFCE
    assert fatura.status is StatusFatura.AUTORIZADA


async def test_repetir_idempotency_key_nfce_devolve_documento_original(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    await _endpoint_nfce(sessao_db)
    chamadas = {"quantidade": 0}

    async def autorizar_uma_vez(**kwargs):
        chamadas["quantidade"] += 1
        return await autorizar_enviado(**kwargs)

    transporte_falso["impl"] = autorizar_uma_vez
    cabecalho = {**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-api-0002"}

    primeira = await cliente.post("/v1/nfce/emitir", json=_pedido_nfce(), headers=cabecalho)
    segunda = await cliente.post("/v1/nfce/emitir", json=_pedido_nfce(), headers=cabecalho)

    assert primeira.status_code == 201
    assert segunda.status_code == 201
    assert segunda.json()["ja_existia"] is True
    assert segunda.json()["chave"] == primeira.json()["chave"]
    assert chamadas["quantidade"] == 1


async def test_rejeicao_nfce_persiste_status_rejeitada(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    await _endpoint_nfce(sessao_db)
    transporte_falso["resposta"] = retorno_nfe(
        "<cStat>225</cStat><xMotivo>Falha no schema</xMotivo>"
    )

    resposta = await cliente.post(
        "/v1/nfce/emitir",
        json=_pedido_nfce(),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-api-0003"},
    )

    assert resposta.status_code == 201
    assert resposta.json()["autorizada"] is False
    documento = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.chave == resposta.json()["chave"])
    )
    assert documento is not None and documento.invoice_id is not None
    fatura = await sessao_db.get(Invoice, documento.invoice_id)
    assert fatura is not None and fatura.status is StatusFatura.REJEITADA


async def test_nfce_sem_endpoint_nao_chama_transporte(
    cliente, tenant_pronto, transporte_falso
) -> None:
    resposta = await cliente.post(
        "/v1/nfce/emitir",
        json=_pedido_nfce(),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-api-0004"},
    )

    assert resposta.status_code == 501
    assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
    assert transporte_falso["impl"] is None


async def test_nfce_chave_legada_sem_escopo_e_barrada(cliente) -> None:
    criado = await cliente.post("/v1/tenants", json={"slug": "nfce-legado", "nome": "NFC-e legado"})
    resposta = await cliente.post(
        "/v1/nfce/emitir",
        json=_pedido_nfce(),
        headers={"X-API-Key": criado.json()["api_key"], "Idempotency-Key": "nfce-api-0005"},
    )

    assert resposta.status_code == 403
    assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"


async def test_nfce_sem_certificado_e_barrada_antes_do_endpoint(cliente, sessao_db) -> None:
    await _endpoint_nfce(sessao_db)
    tenant = await tenant_com_escopo(cliente)
    resposta = await cliente.post(
        "/v1/nfce/emitir",
        json=_pedido_nfce(),
        headers={**tenant["cabecalho"], "Idempotency-Key": "nfce-api-0006"},
    )

    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"


async def test_nfce_mesma_chave_de_nf_e_e_recusada(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    await _endpoint_nfce(sessao_db)
    transporte_falso["impl"] = autorizar_enviado
    cabecalho = {**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-api-0007"}

    nfe = await cliente.post("/v1/nfe/emitir", json=PEDIDO, headers=cabecalho)
    nfce = await cliente.post("/v1/nfce/emitir", json=_pedido_nfce(), headers=cabecalho)

    assert nfe.status_code == 201
    assert nfce.status_code == 409
    assert nfce.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"


async def test_nfce_intencao_sem_documento_nao_reenvia_as_cegas(
    cliente, tenant_pronto, sessao_db
) -> None:
    intencao = Invoice(
        tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
        idempotency_key="nfce-api-0010",
        status=StatusFatura.PROCESSANDO,
        tipo_documento=TipoDocumento.NFCE,
        ambiente=AmbienteFiscal.HOMOLOGACAO,
        valor_servico="0",
        descricao_servico="intenção sintética sem documento",
    )
    sessao_db.add(intencao)
    await sessao_db.commit()

    resposta = await cliente.post(
        "/v1/nfce/emitir",
        json=_pedido_nfce(),
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-api-0010"},
    )

    assert resposta.status_code == 409
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"


async def test_nfce_cota_excedida_e_barrada_antes_de_numerar(
    cliente, tenant_pronto, app_teste
) -> None:
    class CotaCheia:
        async def verificar(self, tenant_id: str) -> None:
            raise CotaDeEmissaoExcedida(17)

    app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: CotaCheia()
    try:
        resposta = await cliente.post(
            "/v1/nfce/emitir",
            json=_pedido_nfce(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-api-0008"},
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_cota, None)

    assert resposta.status_code == 429
    assert resposta.json()["codigo"] == "COTA_EXCEDIDA"


async def test_nfce_limitador_indisponivel_falha_fechada(cliente, tenant_pronto, app_teste) -> None:
    class CotaIndisponivel:
        async def verificar(self, tenant_id: str) -> None:
            raise LimitadorIndisponivel(19)

    app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: CotaIndisponivel()
    try:
        resposta = await cliente.post(
            "/v1/nfce/emitir",
            json=_pedido_nfce(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-api-0009"},
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_cota, None)

    assert resposta.status_code == 503
    assert resposta.json()["codigo"] == "LIMITADOR_INDISPONIVEL"


async def test_nfce_soap_fault_e_504_como_a_queda(
    cliente, tenant_pronto, sessao_db, app_teste
) -> None:
    """O Fault na emissão da NFC-e pela v1 não prova que ela ficou de fora: 504 com `pode_ter_sido_processada` (antes,
    a exceção saía crua: 500)."""
    await _endpoint_nfce(sessao_db)
    registro_padrao.resetar()

    class ComFault:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return (
                b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
                b"<soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
                b"<soap:Reason><soap:Text>falha</soap:Text></soap:Reason></soap:Fault></soap:Body></soap:Envelope>"
            )

    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: ComFault()
    try:
        resposta = await cliente.post(
            "/v1/nfce/emitir",
            json=_pedido_nfce(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-fault-0001"},
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)
        registro_padrao.resetar()
    assert resposta.status_code == 504, resposta.text
    assert resposta.json()["pode_ter_sido_processada"] is True


async def test_nfce_circuito_aberto_e_timeout_nao_reenvia_as_cegas(
    cliente, tenant_pronto, sessao_db, app_teste
) -> None:
    await _endpoint_nfce(sessao_db)
    registro_padrao.resetar()

    class Demora:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: Demora()
    try:
        for indice in range(5):
            resposta = await cliente.post(
                "/v1/nfce/emitir",
                json=_pedido_nfce(),
                headers={
                    **tenant_pronto["cabecalho"],
                    "Idempotency-Key": f"nfce-timeout-{indice:04d}",
                },
            )
            assert resposta.status_code == 504
            assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        sexta = await cliente.post(
            "/v1/nfce/emitir",
            json=_pedido_nfce(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-timeout-0005"},
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)
        registro_padrao.resetar()

    assert sexta.status_code == 504
    assert sexta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert "circuito aberto" in sexta.json()["detail"].lower()


async def test_nfce_timeout_vincula_documento_ambiguo_e_retry_nao_reenvia(
    cliente, tenant_pronto, sessao_db, app_teste
) -> None:
    await _endpoint_nfce(sessao_db)
    registro_padrao.resetar()
    chamadas = {"quantidade": 0}

    class Demora:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            chamadas["quantidade"] += 1
            raise TimeoutError("sem resposta")

    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: Demora()
    cabecalho = {**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-timeout-vinculado"}
    try:
        primeira = await cliente.post("/v1/nfce/emitir", json=_pedido_nfce(), headers=cabecalho)
        documento = await sessao_db.scalar(
            select(FiscalDocument).where(FiscalDocument.codigo_status == "SEM_CONF")
        )
        assert primeira.status_code == 504
        assert documento is not None and documento.invoice_id is not None
        fatura = await sessao_db.get(Invoice, documento.invoice_id)
        assert fatura is not None and fatura.status is StatusFatura.PROCESSANDO

        segunda = await cliente.post("/v1/nfce/emitir", json=_pedido_nfce(), headers=cabecalho)
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)
        registro_padrao.resetar()

    # Sem confirmação a nota pode existir no autorizador: a repetição manda consultar, como na NF-e.
    assert segunda.status_code == 504
    assert segunda.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert "/situacao" in segunda.json()["proxima_acao"]
    assert chamadas["quantidade"] == 1


async def test_nfce_circuito_aberto_deixa_intencao_reprocessavel(
    cliente, tenant_pronto, sessao_db, app_teste
) -> None:
    await _endpoint_nfce(sessao_db)
    registro_padrao.resetar()
    estado = {"falhar": True, "chamadas": 0}

    class Alterna:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            estado["chamadas"] += 1
            if estado["falhar"]:
                raise TimeoutError("sem resposta")
            return await autorizar_enviado(url=url, corpo=corpo, timeout_s=timeout_s)

    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: Alterna()
    chave = "nfce-circuito-reprocessavel"
    try:
        for indice in range(5):
            resposta = await cliente.post(
                "/v1/nfce/emitir",
                json=_pedido_nfce(),
                headers={
                    **tenant_pronto["cabecalho"],
                    "Idempotency-Key": f"nfce-circuito-{indice:04d}",
                },
            )
            assert resposta.status_code == 504
        bloqueada = await cliente.post(
            "/v1/nfce/emitir",
            json=_pedido_nfce(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": chave},
        )
        intencao = await sessao_db.scalar(select(Invoice).where(Invoice.idempotency_key == chave))
        assert bloqueada.status_code == 504
        assert intencao is not None and intencao.status is StatusFatura.ERRO
        assert (
            await sessao_db.scalar(
                select(FiscalDocument).where(FiscalDocument.invoice_id == intencao.id)
            )
            is None
        )

        registro_padrao.resetar()
        estado["falhar"] = False
        recuperada = await cliente.post(
            "/v1/nfce/emitir",
            json=_pedido_nfce(),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": chave},
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)
        registro_padrao.resetar()

    assert recuperada.status_code == 201
    assert recuperada.json()["autorizada"] is True
    assert estado["chamadas"] == 6
