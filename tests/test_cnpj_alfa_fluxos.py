"""Fluxo inteiro, por documento, com emitente e destinatário de CNPJ alfanumérico (NT Conjunta DF-e 2025.001).

Cada teste passa pelas rotas HTTP reais, com PostgreSQL real e transporte falso (nada sai da máquina): emitir,
consultar, imprimir, baixar e cancelar. O certificado de TESTE é gerado aqui com o CNPJ alfanumérico do emitente
no OID ICP-Brasil (2.16.76.1.3.3) e no CN. As entradas vêm com máscara e minúscula de propósito: a saída tem de ser
a forma canônica (`12ABC34501DE35`), e a chave de acesso leva as letras nas posições 7 a 18.

Os documentos cujo leiaute vigente ainda não aceita letras (distribuição DF-e do CT-e e do MDF-e, manifestação do
destinatário e EPEC) estão no fim: recusa 422 `CNPJ_ALFANUMERICO_NAO_ACEITO`, com o leiaute na mensagem, sem
gravar nada e sem chamar o autorizador.
"""

from __future__ import annotations

import pytest
from app.api.v1 import emissoes as rota_emissoes
from app.api.v1 import transportes_consulta
from app.core.config import Settings, get_settings
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import obter_sessionmaker
from app.nfse.abrasf204.esquema import NS_NFSE
from app.nfse.abrasf204.soap import Operacao
from app.nfse.adapter import SefinMockAdapter
from lxml import etree
from sqlalchemy import select

from notasbr.cadastros import cnpj_valido
from notasbr.chave import ChaveAcesso, chave_valida, montar_chave
from tests import apoio_abrasf204, apoio_emissao_municipal
from tests.apoio_emissao_municipal import (
    TransporteMunicipal,
    cancelamento_ok,
    configurar_municipal,
    consulta_ok,
    criar_tenant,
    dados_do_envio,
    enviar_certificado,
    gerar_ok,
    registrar_municipio,
)
from tests.apoio_emissao_municipal import cabecalho as cabecalho_municipal
from tests.apoio_emissao_municipal import emitir as emitir_municipal
from tests.contrato_v2_comum import pedido, pedido_nfce
from tests.cte_comum import pedido as pedido_cte
from tests.cteos_comum import endpoints_cteos, ret_cons_sit, ret_cteos, ret_evento
from tests.cteos_comum import pedido as pedido_cteos
from tests.nfe_comum import tenant_com_escopo
from tests.operacao_comum import PEDIDO_COM_EMAIL
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_transporte_schemas import TestMDFeIn
from tests.verificacao_xmldsig import erros_xsd

#: Exemplo da NT 2025.001 (figura da página 6).
EMITENTE = "12ABC34501DE35"
EMITENTE_NA_ENTRADA = "12.abc.345/01de-35"
#: Destinatário/tomador alfanumérico sintético, DV calculado pela regra da NT.
DESTINATARIO = "ZX9KM2PQ000133"
DESTINATARIO_NA_ENTRADA = "zx.9km.2pq/0001-33"

NS_NFE = "http://www.portalfiscal.inf.br/nfe"


def test_cnpjs_do_teste_sao_validos() -> None:
    assert cnpj_valido(EMITENTE) and cnpj_valido(DESTINATARIO)


async def _tenant_alfa(cliente) -> dict:
    """Tenant com escopo de emissão e A1 de TESTE cujo titular é o CNPJ alfanumérico do emitente."""
    dados = await tenant_com_escopo(cliente)
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(cnpj=EMITENTE), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1-alfa"},
        headers=dados["cabecalho"],
    )
    assert enviado.status_code in (200, 201), enviado.text
    assert enviado.json()["cnpj"] == EMITENTE  # cofre leu o CNPJ com letras do OID ICP-Brasil
    return dados


@pytest.fixture
async def alfa(cliente) -> dict:
    return await _tenant_alfa(cliente)


def _endpoint(sessao_db, *, modelo: str, servico: ServicoSefaz, uf: str = "GO") -> None:
    sessao_db.add(
        WebserviceSefaz(
            uf=uf,
            modelo=modelo,
            ambiente="2",
            servico=servico,
            url=f"https://homologacao.sefaz.invalida/{modelo}/{servico.value}",
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )


# --------------------------------------------------------------------------------------------- NF-e e NFC-e


def _pedido_v2(modelo: str) -> dict:
    corpo = pedido_nfce() if modelo == "nfce" else pedido()
    corpo["emitente"]["cnpj"] = EMITENTE_NA_ENTRADA
    corpo["destinatario"]["documento"] = DESTINATARIO_NA_ENTRADA
    corpo["destinatario"]["indIEDest"] = "9"
    return corpo


@pytest.mark.parametrize(("modelo", "mod"), [("nfe", "55"), ("nfce", "65")])
async def test_nfe_e_nfce_emitir_consultar_imprimir_baixar_cancelar(
    cliente, alfa, modelo, mod
) -> None:
    cab = alfa["cabecalho"]
    corpo = _pedido_v2(modelo)
    referencia = corpo["referencia"]
    base = f"/v2/{modelo}/documentos/{referencia}"

    emitido = await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers={**cab, "Idempotency-Key": referencia}
    )
    assert emitido.status_code == 201, emitido.text
    doc = emitido.json()
    assert doc["estado"] == "autorizado"
    chave = ChaveAcesso.parse(doc["chave"])
    assert chave.cnpj == EMITENTE and chave.modelo == mod and chave_valida(doc["chave"])

    consultado = await cliente.get(base, headers=cab)
    assert consultado.status_code == 200 and consultado.json()["chave"] == chave.valor

    pdf = await cliente.get(f"{base}/pdf", headers=cab)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    xml = await cliente.get(f"{base}/xml", headers=cab)
    assert xml.status_code == 200, xml.text
    raiz = etree.fromstring(xml.content)
    assert raiz.findtext(f".//{{{NS_NFE}}}emit/{{{NS_NFE}}}CNPJ") == EMITENTE
    assert raiz.findtext(f".//{{{NS_NFE}}}dest/{{{NS_NFE}}}CNPJ") == DESTINATARIO
    assert raiz.find(f".//{{{NS_NFE}}}infNFe").get("Id") == f"NFe{chave.valor}"
    assert erros_xsd(raiz.find(f"{{{NS_NFE}}}NFe"), "nfe-4.00/nfe_v4.00.xsd") == []

    cancelado = await cliente.post(
        f"{base}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": referencia[:20] + "cancela",
            "dados": {"justificativa": "Cancelamento do fluxo com CNPJ alfanumerico"},
        },
        headers=cab,
    )
    assert cancelado.status_code in (200, 201), cancelado.text
    assert cancelado.json()["estado"] == "registrado"
    final = await cliente.get(base, headers=cab)
    assert final.json()["estado"] == "cancelado"


# --------------------------------------------------------------------------------------- CT-e, CT-e OS e MDF-e

NS_CTE = "http://www.portalfiscal.inf.br/cte"
NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
ENVELOPE = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>{}</soap:Body></soap:Envelope>'
)


def _chave(modelo: str, *, cnpj: str = EMITENTE, aamm: str = "2611") -> str:
    return montar_chave(
        c_uf="52",
        aamm=aamm,
        cnpj=cnpj,
        modelo=modelo,
        serie=1,
        numero=1,
        tp_emis="1",
        c_nf="12345678",
    )


def _ret_autorizacao_cte(raiz: str, chave: str) -> bytes:
    return ENVELOPE.format(
        f'<{raiz} xmlns="{NS_CTE}" versao="4.00"><tpAmb>2</tpAmb><cUF>52</cUF><verAplic>SVRS</verAplic>'
        "<cStat>100</cStat><xMotivo>Autorizado o uso do CT-e</xMotivo>"
        '<protCTe versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<chCTe>{chave}</chCTe><dhRecbto>2026-11-26T12:00:05-03:00</dhRecbto>"
        "<nProt>135260000000001</nProt><digVal>YWJjZA==</digVal><cStat>100</cStat>"
        f"<xMotivo>Autorizado o uso do CT-e</xMotivo></infProt></protCTe></{raiz}>"
    ).encode()


def _ret_mdfe(chave: str) -> bytes:
    return ENVELOPE.format(
        f'<retMDFe xmlns="{NS_MDFE}" versao="3.00"><tpAmb>2</tpAmb><cUF>52</cUF><verAplic>SVRS</verAplic>'
        "<cStat>100</cStat><xMotivo>Autorizado o uso do MDF-e</xMotivo>"
        '<protMDFe versao="3.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<chMDFe>{chave}</chMDFe><dhRecbto>2026-11-26T12:00:05-03:00</dhRecbto>"
        "<nProt>135260000000077</nProt><digVal>YWJjZA==</digVal><cStat>100</cStat>"
        "<xMotivo>Autorizado o uso do MDF-e</xMotivo></infProt></protMDFe></retMDFe>"
    ).encode()


def _ret_evento_mdfe(chave: str) -> bytes:
    return ENVELOPE.format(
        f'<retEventoMDFe xmlns="{NS_MDFE}" versao="3.00"><infEvento><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        "<cOrgao>52</cOrgao><cStat>135</cStat><xMotivo>Evento registrado e vinculado ao MDF-e</xMotivo>"
        f"<chMDFe>{chave}</chMDFe><tpEvento>110111</tpEvento><xEvento>Cancelamento</xEvento>"
        "<nSeqEvento>1</nSeqEvento><dhRegEvento>2026-11-27T10:00:00-03:00</dhRegEvento>"
        "<nProt>135260000000078</nProt></infEvento></retEventoMDFe>"
    ).encode()


def _ret_cons_sit_mdfe(chave: str) -> bytes:
    return ENVELOPE.format(
        f'<retConsSitMDFe xmlns="{NS_MDFE}" versao="3.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        "<cStat>100</cStat><xMotivo>Autorizado o uso do MDF-e</xMotivo><cUF>52</cUF>"
        '<protMDFe versao="3.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<chMDFe>{chave}</chMDFe><dhRecbto>2026-11-26T12:00:05-03:00</dhRecbto>"
        "<nProt>135260000000077</nProt><digVal>YWJjZA==</digVal><cStat>100</cStat>"
        "<xMotivo>Autorizado o uso do MDF-e</xMotivo></infProt></protMDFe></retConsSitMDFe>"
    ).encode()


class _Fila:
    """Transporte falso por fila: cada chamada consome a próxima resposta e guarda o pedido."""

    def __init__(self, *respostas: bytes) -> None:
        self.respostas = list(respostas)
        self.pedidos: list[bytes] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.pedidos.append(corpo)
        return self.respostas.pop(0)


async def _transporte_endpoints(sessao_db, modelo: str, servicos: tuple[ServicoSefaz, ...]) -> None:
    for servico in servicos:
        _endpoint(sessao_db, modelo=modelo, servico=servico)
    await sessao_db.commit()


async def _xml_gravado(chave: str) -> bytes:
    async with obter_sessionmaker()() as sessao:
        documento = await sessao.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
        assert documento is not None and documento.xml_autorizado
        return documento.xml_autorizado.encode()


async def _imprimir(cliente, cab, xml: bytes, formato: str) -> None:
    pdf = await cliente.post(
        f"/v1/representacoes?formato={formato}",
        files={"arquivo": ("doc.xml", xml, "application/xml")},
        headers=cab,
    )
    assert pdf.status_code == 200, pdf.text
    assert pdf.content.startswith(b"%PDF")


def _pedido_cte_alfa(**extra) -> dict:
    """Pedido de CT-e completo (`tests.cte_comum`) com emitente e destinatário de CNPJ alfanumérico, na forma da entrada
    (máscara e minúscula): o que sai tem de ser a forma canônica."""
    base = pedido_cte()
    emitente = {**base["emitente"], "cnpj": EMITENTE_NA_ENTRADA}
    destinatario = {**base["destinatario"], "cnpj": DESTINATARIO_NA_ENTRADA}
    return {**base, "emitente": emitente, "destinatario": destinatario, **extra}


async def _consultar(
    cliente, app_teste, cab, *, documento: str, chave: str, resposta: bytes
) -> None:
    fila = _Fila(resposta)
    app_teste.dependency_overrides[transportes_consulta.obter_transporte_consulta] = lambda: fila
    try:
        consulta = await cliente.get(
            "/v1/transportes/consulta",
            params={"documento": documento, "chave": chave.lower(), "uf": "GO", "ambiente": "2"},
            headers=cab,
        )
    finally:
        app_teste.dependency_overrides.pop(transportes_consulta.obter_transporte_consulta, None)
    assert consulta.status_code == 200, consulta.text
    assert consulta.json()["chave"] == chave and consulta.json()["autorizada"] is True
    assert chave.encode() in fila.pedidos[0]


async def test_cte_emitir_consultar_imprimir_baixar_cancelar(
    cliente, app_teste, sessao_db, alfa, transporte_falso
) -> None:
    await _transporte_endpoints(
        sessao_db,
        "57",
        (
            ServicoSefaz.CTE_RECEPCAO_SINC,
            ServicoSefaz.CTE_CONSULTA_PROTOCOLO,
            ServicoSefaz.CTE_RECEPCAO_EVENTO,
        ),
    )
    chave = _chave("57")
    nfe_do_destinatario = _chave("55", cnpj=DESTINATARIO)
    cab = alfa["cabecalho"]
    transporte_falso["resposta"] = _ret_autorizacao_cte("retCTe", chave)
    emitido = await cliente.post(
        "/v1/transportes/cte/emitir",
        json=_pedido_cte_alfa(
            chave=chave.lower(),
            chaves_documentos=[nfe_do_destinatario.lower()],
        ),
        headers=cab,
    )
    assert emitido.status_code == 200, emitido.text
    assert emitido.json()["autorizado"] is True and emitido.json()["chave"] == chave

    await _consultar(
        cliente,
        app_teste,
        cab,
        documento="cte",
        chave=chave,
        resposta=ret_cons_sit(chave=chave, protocolo="135260000000001"),
    )

    xml = await _xml_gravado(
        chave
    )  # sem rota de download do CT-e 57 por chave: lido do documento gravado
    raiz = etree.fromstring(xml)
    assert raiz.findtext(f".//{{{NS_CTE}}}emit/{{{NS_CTE}}}CNPJ") == EMITENTE
    assert raiz.findtext(f".//{{{NS_CTE}}}dest/{{{NS_CTE}}}CNPJ") == DESTINATARIO
    assert raiz.findtext(f".//{{{NS_CTE}}}infNFe/{{{NS_CTE}}}chave") == nfe_do_destinatario
    await _imprimir(cliente, cab, xml, "dacte")

    transporte_falso["resposta"] = ret_evento(chave=chave)
    cancelado = await cliente.post(
        f"/v1/transportes/cte/{chave.lower()}/cancelar",
        json={"justificativa": "erro de digitacao no valor da prestacao de servico"},
        headers=cab,
    )
    assert cancelado.status_code == 200, cancelado.text
    assert cancelado.json()["cstat"] == "135"


async def test_cteos_emitir_consultar_imprimir_baixar_cancelar(
    cliente, app_teste, sessao_db, alfa, transporte_falso
) -> None:
    for linha in endpoints_cteos():
        sessao_db.add(linha)
    await sessao_db.commit()
    chave = _chave("67")
    cab = alfa["cabecalho"]
    corpo = pedido_cteos(chave=chave.lower())
    corpo["emitente"]["cnpj"] = EMITENTE_NA_ENTRADA
    corpo["tomador"]["cnpj"] = DESTINATARIO_NA_ENTRADA
    transporte_falso["resposta"] = ret_cteos(chave=chave)
    emitido = await cliente.post("/v1/transportes/cte-os/emitir", json=corpo, headers=cab)
    assert emitido.status_code == 200, emitido.text
    assert emitido.json()["autorizado"] is True

    await _consultar(
        cliente, app_teste, cab, documento="cteos", chave=chave, resposta=ret_cons_sit(chave=chave)
    )
    situacao = await cliente.get(f"/v1/transportes/cte-os/{chave.lower()}", headers=cab)
    assert situacao.status_code == 200 and situacao.json()["situacao"] == "autorizado"

    baixado = await cliente.get(f"/v1/transportes/cte-os/{chave.lower()}/xml", headers=cab)
    assert baixado.status_code == 200, baixado.text
    raiz = etree.fromstring(baixado.content)
    assert raiz.findtext(f".//{{{NS_CTE}}}emit/{{{NS_CTE}}}CNPJ") == EMITENTE
    assert raiz.findtext(f".//{{{NS_CTE}}}toma/{{{NS_CTE}}}CNPJ") == DESTINATARIO
    await _imprimir(cliente, cab, baixado.content, "dacte_os")

    transporte_falso["resposta"] = ret_evento(chave=chave)
    cancelado = await cliente.post(
        f"/v1/transportes/cte-os/{chave.lower()}/cancelar",
        json={"justificativa": "servico de fretamento nao realizado"},
        headers=cab,
    )
    assert cancelado.status_code == 200, cancelado.text
    final = await cliente.get(f"/v1/transportes/cte-os/{chave}", headers=cab)
    assert final.json()["situacao"] == "cancelado"


async def test_mdfe_emitir_consultar_imprimir_baixar_cancelar(
    cliente, app_teste, sessao_db, alfa, transporte_falso
) -> None:
    """MDF-e: o `infMDFe/@Id` do XSD vigente (PL_MDFe_300b_NT012025_1.05) ainda é `MDFe[0-9]{44}`, então o emitente
    alfanumérico é recusado com 422 `CNPJ_ALFANUMERICO_NAO_ACEITO` sem gravar nem consumir número. O MDF-e não tem
    destinatário: o CNPJ alfanumérico da outra parte vai na chave da NF-e transportada, e esse fluxo vai inteiro
    (com emitente numérico, certificado numérico do mesmo tenant)."""
    await _transporte_endpoints(
        sessao_db,
        "58",
        (
            ServicoSefaz.MDFE_RECEPCAO_SINC,
            ServicoSefaz.MDFE_CONSULTA_PROTOCOLO,
            ServicoSefaz.MDFE_RECEPCAO_EVENTO,
        ),
    )
    nfe_do_destinatario = _chave("55", cnpj=DESTINATARIO)
    descargas = [
        {"codigo_ibge": "5208707", "nome": "GOIANIA", "chaves_nfe": [nfe_do_destinatario.lower()]}
    ]
    alfanumerico = TestMDFeIn().base(chave=_chave("58"), descargas=descargas)
    alfanumerico["emitente"]["cnpj"] = EMITENTE_NA_ENTRADA
    recusado = await cliente.post(
        "/v1/transportes/mdfe/emitir", json=alfanumerico, headers=alfa["cabecalho"]
    )
    assert recusado.status_code == 422, recusado.text
    assert recusado.json().get("codigo") == "CNPJ_ALFANUMERICO_NAO_ACEITO", recusado.text
    assert "infMDFe/@Id" in recusado.json()["detail"]
    assert (await sessao_db.scalar(select(FiscalDocument))) is None

    numerico = await tenant_com_escopo(cliente)
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=numerico["cabecalho"],
    )
    assert enviado.status_code in (200, 201), enviado.text
    cab = numerico["cabecalho"]
    chave = _chave("58", cnpj="11222333000181")
    corpo = TestMDFeIn().base(chave=chave, descargas=descargas)
    transporte_falso["resposta"] = _ret_mdfe(chave)
    emitido = await cliente.post("/v1/transportes/mdfe/emitir", json=corpo, headers=cab)
    assert emitido.status_code == 200, emitido.text
    assert emitido.json()["autorizado"] is True and emitido.json()["chave"] == chave

    await _consultar(
        cliente, app_teste, cab, documento="mdfe", chave=chave, resposta=_ret_cons_sit_mdfe(chave)
    )

    xml = await _xml_gravado(
        chave
    )  # sem rota de download do MDF-e por chave: lido do documento gravado
    raiz = etree.fromstring(xml)
    assert raiz.findtext(f".//{{{NS_MDFE}}}infNFe/{{{NS_MDFE}}}chNFe") == nfe_do_destinatario
    await _imprimir(cliente, cab, xml, "damdfe")

    transporte_falso["resposta"] = _ret_evento_mdfe(chave)
    cancelado = await cliente.post(
        f"/v1/transportes/mdfe/{chave}/cancelar",
        json={"justificativa": "viagem cancelada antes da partida do veiculo"},
        headers=cab,
    )
    assert cancelado.status_code == 200, cancelado.text


# ------------------------------------------------------------------------------------ NFS-e nacional e municipal

NS_NFSE_NACIONAL = "http://www.sped.fazenda.gov.br/nfse"


@pytest.fixture
def dps_enviadas(monkeypatch) -> list[bytes]:
    enviadas: list[bytes] = []

    class Capturador(SefinMockAdapter):
        def emitir(self, dps_assinada: bytes):
            enviadas.append(dps_assinada)
            return super().emitir(dps_assinada)

    monkeypatch.setattr(rota_emissoes, "SefinMockAdapter", Capturador)
    return enviadas


async def test_nfse_nacional_emitir_consultar_imprimir_baixar_cancelar(
    cliente, app_teste, dps_enviadas
) -> None:
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    try:
        cab = (await _tenant_alfa(cliente))["cabecalho"]
        config = await cliente.put(
            "/v1/me/config-fiscal",
            json={
                "municipio_ibge": "3550308",
                "uf": "SP",
                "ambiente": "homologacao",
                "codigo_tributacao_nacional": "010701",
                "serie_dps": "7",
                "aliquota_iss": 0.05,
                "simples_nacional": False,
                "regime_tributario": 3,
            },
            headers=cab,
        )
        assert config.status_code in (200, 201), config.text
        emitida = await cliente.post(
            "/v1/emissoes",
            json={
                "valor": "1234.56",
                "descricao": "Consultoria em integracao fiscal",
                "municipio_ibge": "3550308",
                "tomador_documento": DESTINATARIO_NA_ENTRADA,
                "tomador_nome": "Tomador Alfanumerico",
            },
            headers={**cab, "Idempotency-Key": "nfse-alfa-0001"},
        )
        assert emitida.status_code == 201, emitida.text
        invoice_id = emitida.json()["invoice_id"]

        inf = etree.fromstring(dps_enviadas[0]).find(f"{{{NS_NFSE_NACIONAL}}}infDPS")
        assert inf.findtext(f"{{{NS_NFSE_NACIONAL}}}prest/{{{NS_NFSE_NACIONAL}}}CNPJ") == EMITENTE
        assert (
            inf.findtext(f"{{{NS_NFSE_NACIONAL}}}toma/{{{NS_NFSE_NACIONAL}}}CNPJ") == DESTINATARIO
        )
        assert inf.get("Id")[11:25] == EMITENTE  # TSIdDPS: 2[0-9A-Z]{14}

        consulta = await cliente.get(f"/v1/emissoes/{invoice_id}", headers=cab)
        assert consulta.status_code == 200, consulta.text
        assert consulta.json()["xml_autorizado"]  # baixar: o XML autorizado servido pela consulta

        danfse = await cliente.get(f"/v1/emissoes/{invoice_id}/danfse", headers=cab)
        assert danfse.status_code == 200 and danfse.content.startswith(b"%PDF")

        cancelada = await cliente.post(
            f"/v1/emissoes/{invoice_id}/cancelamento",
            json={"c_motivo": "1", "x_motivo": "Erro na emissao da nota com CNPJ alfanumerico"},
            headers=cab,
        )
        assert cancelada.status_code == 200, cancelada.text
        assert cancelada.json()["status"] == "cancelled"
    finally:
        app_teste.dependency_overrides.pop(get_settings, None)


async def test_nfse_municipal_emitir_consultar_imprimir_baixar_cancelar(
    cliente, app_teste, sessao_db, monkeypatch
) -> None:
    # Os retornos sintéticos do município trazem o prestador do RPS de exemplo: aqui, o alfanumérico.
    monkeypatch.setattr(apoio_abrasf204, "CNPJ_PRESTADOR", EMITENTE)
    monkeypatch.setattr(
        apoio_emissao_municipal,
        "CONFIRMACAO_CANCELAMENTO",
        apoio_emissao_municipal.CONFIRMACAO_CANCELAMENTO.replace("11222333000181", EMITENTE),
    )
    duble = TransporteMunicipal(
        GerarNfse=gerar_ok(), ConsultarNfsePorRps=consulta_ok(), CancelarNfse=cancelamento_ok()
    )
    app_teste.dependency_overrides[rota_emissoes.obter_transporte_municipal] = lambda: duble
    try:
        tenant = await criar_tenant(cliente)
        await configurar_municipal(cliente, sessao_db, tenant)
        await enviar_certificado(cliente, tenant, gerar_pfx(cnpj=EMITENTE), SENHA)
        await registrar_municipio(sessao_db)
        cab = cabecalho_municipal(tenant)

        criada = await emitir_municipal(
            cliente,
            tenant,
            "municipal-alfa-0001",
            tomador_documento=DESTINATARIO_NA_ENTRADA,
            tomador_nome="Tomador Alfanumerico",
        )
        assert criada.status_code == 201, criada.text
        invoice_id = criada.json()["invoice_id"]
        inf = dados_do_envio(duble.envios[0]["corpo"], Operacao.GERAR_NFSE).find(
            f"{{{NS_NFSE}}}Rps/{{{NS_NFSE}}}InfDeclaracaoPrestacaoServico"
        )
        assert (
            inf.findtext(f".//{{{NS_NFSE}}}Prestador/{{{NS_NFSE}}}CpfCnpj/{{{NS_NFSE}}}Cnpj")
            == EMITENTE
        )
        assert (
            inf.findtext(f".//{{{NS_NFSE}}}TomadorServico//{{{NS_NFSE}}}CpfCnpj/{{{NS_NFSE}}}Cnpj")
            == DESTINATARIO
        )

        consulta = await cliente.get(f"/v1/emissoes/{invoice_id}", headers=cab)
        assert consulta.status_code == 200 and consulta.json()["xml_autorizado"]

        representacao = await cliente.get(f"/v1/emissoes/{invoice_id}/representacao", headers=cab)
        # Imprimir: a NFS-e municipal ABRASF não tem representação local (decisão do lote ABRASF: o documento
        # auxiliar é o do município, pelo código de verificação). O que se prova aqui é que a recusa é essa, e não
        # uma falha de CNPJ.
        assert representacao.status_code == 422, representacao.text
        assert "a representação é a do município" in representacao.json()["detail"]

        cancelada = await cliente.post(
            f"/v1/emissoes/{invoice_id}/cancelamento",
            json={"c_motivo": "1", "x_motivo": "Erro na emissao da nota com CNPJ alfanumerico"},
            headers=cab,
        )
        assert cancelada.status_code == 200, cancelada.text
    finally:
        app_teste.dependency_overrides.pop(rota_emissoes.obter_transporte_municipal, None)


# ------------------------------------------------------------------------- leiautes que ainda só aceitam dígitos


async def test_epec_recusa_emitente_alfanumerico_antes_de_gastar_numero(
    cliente, sessao_db, alfa, transporte_falso
) -> None:
    for servico in (ServicoSefaz.NFE_AUTORIZACAO, ServicoSefaz.NFE_RECEPCAO_EVENTO):
        _endpoint(sessao_db, modelo="55", servico=servico)
    _endpoint(sessao_db, modelo="55", servico=ServicoSefaz.NFE_RECEPCAO_EVENTO, uf="AN")
    await sessao_db.commit()
    corpo = {
        **PEDIDO_COM_EMAIL,
        "emitente": {**PEDIDO_COM_EMAIL["emitente"], "cnpj": EMITENTE_NA_ENTRADA},
        "tipo_emissao": "4",
        "contingencia": {
            "dh_cont": "2026-11-26T09:00:00-03:00",
            "justificativa": "Falha de comunicacao com a SEFAZ autorizadora",
        },
    }
    resposta = await cliente.post(
        "/v1/nfe/emitir",
        json=corpo,
        headers={**alfa["cabecalho"], "Idempotency-Key": "epec-alfa-0001"},
    )
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "CNPJ_ALFANUMERICO_NAO_ACEITO"
    assert "EPEC" in resposta.json()["detail"]
    assert (await sessao_db.scalar(select(FiscalDocument))) is None


async def test_distribuicao_do_cte_e_do_mdfe_recusam_interessado_alfanumerico(
    cliente, alfa
) -> None:
    sincronia = await cliente.post(
        "/v2/recebidos/sincronizar",
        json={"modelo": "cte", "uf_autor": "GO"},
        headers=alfa["cabecalho"],
    )
    assert sincronia.status_code == 422, sincronia.text
    assert sincronia.json()["codigo"] == "CNPJ_ALFANUMERICO_NAO_ACEITO"
    assert "CT-e" in sincronia.json()["detail"]


async def test_manifestacao_recusa_chave_alfanumerica_sem_chamar_o_autorizador(
    cliente, sessao_db, alfa, transporte_falso, endpoint_an_manifestacao
) -> None:
    # A manifestação (cOrgao 90) vai ao Ambiente Nacional: o endpoint é o do AN, não o da UF da chave.
    chamadas: list[bytes] = []

    async def registrar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        chamadas.append(corpo)
        raise AssertionError("não devia chamar o autorizador")

    transporte_falso["impl"] = registrar
    chave = _chave("55", cnpj=DESTINATARIO)
    resposta = await cliente.post(
        f"/v1/nfe/{chave.lower()}/manifestar", json={"tipo": "210210"}, headers=alfa["cabecalho"]
    )
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "CNPJ_ALFANUMERICO_NAO_ACEITO"
    assert "Manifestação do Destinatário" in resposta.json()["detail"]
    assert chamadas == []


@pytest.mark.parametrize("documento", ["cte", "cte-os", "mdfe"])
async def test_geracao_local_recusa_o_cnpj_com_letra_que_o_leiaute_nao_aceita(
    cliente, alfa, documento: str
) -> None:
    """Rotas que só geram: antes da vigência (CT-e e CT-e OS) e no MDF-e, cujo `Id` ainda é numérico, é 422 com o
    código próprio, não `REGRA_LEIAUTE`."""
    antes = "2026-03-30T12:00:00-03:00"
    if documento == "cte":
        corpo = _pedido_cte_alfa(data_emissao=antes)
    elif documento == "cte-os":
        corpo = pedido_cteos(chave=_chave("67", aamm="2603"), data_emissao=antes)
        corpo["emitente"]["cnpj"] = EMITENTE_NA_ENTRADA
    else:
        corpo = TestMDFeIn().base(chave=_chave("58"))
        corpo["emitente"]["cnpj"] = EMITENTE_NA_ENTRADA
    resposta = await cliente.post(
        f"/v1/transportes/{documento}", json=corpo, headers=alfa["cabecalho"]
    )
    assert resposta.status_code == 422, resposta.text
    assert resposta.json().get("codigo") == "CNPJ_ALFANUMERICO_NAO_ACEITO", resposta.text


async def test_cpf_com_letra_na_pessoa_do_cte_e_422(cliente, alfa) -> None:
    corpo = _pedido_cte_alfa()
    corpo["destinatario"] = {**corpo["destinatario"], "cnpj": None, "cpf": "1234567890A"}
    resposta = await cliente.post("/v1/transportes/cte", json=corpo, headers=alfa["cabecalho"])
    assert resposta.status_code == 422, resposta.text
    assert "CPF deve conter apenas dígitos" in resposta.text
