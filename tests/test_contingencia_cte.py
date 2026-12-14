"""Contingência do CT-e (57) e do CT-e OS (67) por rota HTTP + PostgreSQL + transporte falso.

MOC CT-e 4.00 (`sources/oficiais/insumos-2026-12-03/cte/manuais/`), conferido trecho a trecho em
`tests/test_contingencia_regras.py`:

- **EPEC** (tpEmis 4, só modelo 57; §6.1 e §11.3.4): CT-e gerado com tpEmis 4 na chave, sem `dhCont`/`xJust`
  (Anexo I G008), QR Code com `sign` RSA-SHA1 da chave pelo certificado que assina (§9.2.2; G215); evento 110113
  com os dados do próprio CT-e, assinado, validado no XSD do evento e enviado à **SVC da UF**; registro `136`,
  `631` = já registrado; DACTE "emissão em contingência" com o protocolo do evento; transmissão posterior à SEFAZ
  autorizadora com a **mesma chave** em até 168 h;
- **SVC-RS/SVC-SP** (tpEmis 7/8, modelos 57 e 67; §11.3.3): SVC da UF (mapa oficial; G011) e em operação
  (`113`, §4.6.5 M04) antes de gerar; autorização na própria SVC, sem transmissão posterior;
- **N/A**: EPEC no CT-e OS (§11.3.4, "Apenas modelo 57") é recusado na borda e nas regras.

Nada sai da máquina: todo endereço é `.invalido` e o transporte é falso.
"""

from __future__ import annotations

import base64
import gzip
from datetime import datetime, timedelta

import pytest
from app.contingencia.cte import AUTORIZADOR_DA_SVC
from app.core.fiscal import FUSO_BRASILIA
from app.core.resiliencia import registro_padrao
from app.cte import evento as evento_cte
from app.cte import qrcode
from app.danfe.comum import TEXTO_EPEC_CTE
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from lxml import etree
from sqlalchemy import select

from notasbr.chave import montar_chave
from tests import cteos_comum
from tests.golden_pdf import colapsar, texto_normalizado
from tests.test_contingencia_nfe import FAULT, Roteador
from tests.test_cte_evento_rotas import schema
from tests.test_transporte_schemas import cte, parte

NS = "http://www.portalfiscal.inf.br/cte"
EMISSAO = datetime.now(FUSO_BRASILIA).replace(microsecond=0) - timedelta(hours=1)
JUSTIFICATIVA = "Falha de comunicacao do emitente com a SEFAZ"
URL_NORMAL = "https://cte-homologacao.go.invalido/ws/CTeRecepcaoSincV4"
URL_SVSP = "https://homologacao.svsp.invalido/CTeWS/WS/"
URL_SVC_RECEPCAO = URL_SVSP + "CTeRecepcaoSincV4.asmx"
URL_SVC_OS = URL_SVSP + "CTeRecepcaoOSV4.asmx"
URL_SVC_STATUS = URL_SVSP + "CTeStatusServicoV4.asmx"
URL_SVC_EVENTO = URL_SVSP + "CTeRecepcaoEventoV4.asmx"
PROTOCOLO_EPEC = "135260000000777"


def chave(tp_emis: str, *, modelo: str = "57", numero: int = 1) -> str:
    return montar_chave(
        c_uf="52",
        aamm=f"{EMISSAO:%y%m}",
        cnpj="11222333000181",
        modelo=modelo,
        serie="1",
        numero=str(numero),
        tp_emis=tp_emis,
        c_nf="12345678",
    )


CHAVE_EPEC = chave("4")
CHAVE_SVC = chave("8")
CHAVE_SVC_OS = chave("8", modelo="67")


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


@pytest.fixture
def roteador(transporte_falso) -> Roteador:
    rota = Roteador()
    transporte_falso["impl"] = rota
    return rota


def _linha_ws(modelo: str, uf: str, servico: ServicoSefaz, url: str, autorizador: str):
    return WebserviceSefaz(
        modelo=modelo,
        uf=uf,
        ambiente="2",
        servico=servico,
        url=url,
        versao_layout="4.00",
        versao_soap="1.2",
        fonte_url="https://www.cte.fazenda.gov.br/portal/webServices.aspx",
        autorizador=autorizador,
    )


@pytest.fixture
async def endpoints(sessao_db):
    """GO autoriza na SVRS e usa a SVC-SP (mapa oficial); a SVC-SP atende nos endereços da SVSP (UF SP)."""
    sessao_db.add_all(
        [
            _linha_ws("57", "GO", ServicoSefaz.CTE_RECEPCAO_SINC, URL_NORMAL, "SVRS"),
            _linha_ws("57", "SP", ServicoSefaz.CTE_RECEPCAO_SINC, URL_SVC_RECEPCAO, "SVSP"),
            _linha_ws("57", "SP", ServicoSefaz.CTE_STATUS, URL_SVC_STATUS, "SVSP"),
            _linha_ws("57", "SP", ServicoSefaz.CTE_RECEPCAO_EVENTO, URL_SVC_EVENTO, "SVSP"),
            _linha_ws("67", "SP", ServicoSefaz.CTE_RECEPCAO_OS, URL_SVC_OS, "SVSP"),
            _linha_ws("67", "SP", ServicoSefaz.CTE_STATUS, URL_SVC_STATUS, "SVSP"),
        ]
    )
    await sessao_db.commit()


def ret_cte(chave_retorno: str, cstat: str = "100", *, tp_amb: str = "2") -> bytes:
    protocolo = ""
    if cstat in {"100", "150"}:
        protocolo = (
            f'<protCTe versao="4.00"><infProt><tpAmb>{tp_amb}</tpAmb><verAplic>SVRS</verAplic>'
            f"<chCTe>{chave_retorno}</chCTe><dhRecbto>2026-12-14T10:00:00-03:00</dhRecbto>"
            f"<nProt>152260000000321</nProt><digVal>YWJjZA==</digVal><cStat>{cstat}</cStat>"
            f"<xMotivo>Autorizado o uso do CT-e</xMotivo></infProt></protCTe>"
        )
    retorno = (
        f'<retCTe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><cUF>52</cUF><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Retorno {cstat}</xMotivo>{protocolo}</retCTe>"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f"{retorno}</soap:Body></soap:Envelope>"
    ).encode()


def ret_status(cstat: str = "113") -> bytes:
    retorno = (
        f'<retConsStatServCTe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVSP</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Servico SVC em operacao</xMotivo><cUF>52</cUF>"
        "<dhRecbto>2026-12-14T09:00:00-03:00</dhRecbto></retConsStatServCTe>"
    )
    return cteos_comum.envelope(
        retorno, resultado="cteStatusServicoCTResult", servico="CTeStatusServicoV4"
    )


def ret_epec(cstat: str = "136", *, chave_retorno: str = CHAVE_EPEC, **extra) -> bytes:
    return cteos_comum.ret_evento(
        cstat,
        tipo="110113",
        chave=chave_retorno,
        motivo="Evento registrado",
        protocolo=PROTOCOLO_EPEC,
        **extra,
    )


def pedido_epec(**extra) -> dict:
    base = {
        "chave": CHAVE_EPEC,
        "tipo_emissao": "4",
        "justificativa_epec": JUSTIFICATIVA,
        "data_emissao": EMISSAO.isoformat(),
    }
    return cte(**{**base, **extra})


async def _emitir(cliente, tenant_pronto, corpo: dict, rota: str = "/v1/transportes/cte/emitir"):
    return await cliente.post(rota, json=corpo, headers=tenant_pronto["cabecalho"])


def _evento_enviado(roteador: Roteador) -> etree._Element:
    (corpo,) = [corpo for url, corpo in roteador.enviados if url == URL_SVC_EVENTO]
    return etree.fromstring(corpo).find(f".//{{{NS}}}eventoCTe")


# ------------------------------------------------------------------------------------------------ EPEC (57)


async def test_epec_emite_registra_na_svc_imprime_e_transmite_com_a_mesma_chave(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db
) -> None:
    roteador.respostas[URL_SVC_EVENTO] = ret_epec()
    roteador.respostas[URL_NORMAL] = ret_cte(CHAVE_EPEC)

    emitido = await _emitir(cliente, tenant_pronto, pedido_epec())

    assert emitido.status_code == 200, emitido.text
    corpo = emitido.json()
    assert corpo["autorizado"] is False and corpo["cstat"] == "136"
    assert roteador.urls() == [URL_SVC_EVENTO], "o CT-e em EPEC não é transmitido na emissão"
    cont = corpo["contingencia"]
    assert (cont["modelo"], cont["tp_emis"], cont["modalidade"]) == ("57", "4", "EPEC")
    assert cont["status"] == "pendente" and cont["epec_protocolo"] == PROTOCOLO_EPEC
    assert cont["justificativa"] == JUSTIFICATIVA and cont["dh_cont"] is None
    assert datetime.fromisoformat(cont["prazo_transmissao"]) == EMISSAO + timedelta(hours=168)
    assert datetime.fromisoformat(cont["epec_registrado_em"]) == datetime.fromisoformat(
        "2026-11-27T10:00:00-03:00"
    )

    documento = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.chave == CHAVE_EPEC)
    )
    assinado = documento.xml_assinado.encode()
    raiz = etree.fromstring(assinado)
    ide = raiz.find(f".//{{{NS}}}ide")
    assert ide.findtext(f"{{{NS}}}tpEmis") == "4"
    assert ide.find(f"{{{NS}}}dhCont") is None and ide.find(f"{{{NS}}}xJust") is None
    qr = raiz.findtext(f".//{{{NS}}}qrCodCTe")
    assert qr.startswith(
        f"{qrcode.url_consulta(uf='GO', ambiente='2')}?chCTe={CHAVE_EPEC}&tpAmb=2&sign="
    )
    certificado = raiz.findtext(".//{http://www.w3.org/2000/09/xmldsig#}X509Certificate")
    x509.load_der_x509_certificate(base64.b64decode(certificado)).public_key().verify(
        base64.b64decode(qr.split("&sign=")[1]),
        CHAVE_EPEC.encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA1(),
    )

    # O evento: 110113, nSeqEvento 1, assinado, nos dois XSD e com os dados do próprio CT-e (G187 a G192).
    evento = _evento_enviado(roteador)
    inf = evento.find(f"{{{NS}}}infEvento")
    assert inf.findtext(f"{{{NS}}}tpEvento") == evento_cte.TIPO_EPEC
    assert inf.findtext(f"{{{NS}}}nSeqEvento") == "1"
    assert inf.findtext(f"{{{NS}}}chCTe") == CHAVE_EPEC
    assert schema(evento_cte.SCHEMA_EVENTO).validate(evento)
    epec = inf.find(f"{{{NS}}}detEvento/{{{NS}}}evEPECCTe")
    assert schema(evento_cte.SCHEMA_DO_DETALHE["evEPECCTe"]).validate(
        etree.fromstring(etree.tostring(epec))
    )
    assert epec.findtext(f"{{{NS}}}xJust") == JUSTIFICATIVA
    assert epec.findtext(f"{{{NS}}}vTPrest") == raiz.findtext(f".//{{{NS}}}vPrest/{{{NS}}}vTPrest")
    assert epec.findtext(f"{{{NS}}}vICMS") == raiz.findtext(f".//{{{NS}}}ICMS00/{{{NS}}}vICMS")
    assert epec.findtext(f"{{{NS}}}vCarga") == raiz.findtext(f".//{{{NS}}}infCarga/{{{NS}}}vCarga")
    assert epec.findtext(f"{{{NS}}}dhEmi") == ide.findtext(f"{{{NS}}}dhEmi")
    assert epec.findtext(f"{{{NS}}}toma4/{{{NS}}}toma") == "3"
    assert epec.findtext(f"{{{NS}}}toma4/{{{NS}}}CNPJ") == "11222333000181"
    assert epec.findtext(f"{{{NS}}}toma4/{{{NS}}}UF") == "GO"
    assert epec.findtext(f"{{{NS}}}tpCTe") == "0"

    # Trilha: emissão em contingência e EPEC, na mesma ordem.
    acoes = (
        await sessao_db.scalars(
            select(AuditoriaEvento.acao).where(AuditoriaEvento.recurso_id == CHAVE_EPEC)
        )
    ).all()
    assert {"cte.emissao", "contingencia.epec"} <= set(acoes)

    # DACTE em contingência: a expressão e o protocolo do EPEC no lugar do de autorização.
    dacte = await cliente.get(
        f"/v1/contingencia/{CHAVE_EPEC}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert dacte.status_code == 200, dacte.text
    texto = colapsar(texto_normalizado(dacte.content))
    assert TEXTO_EPEC_CTE in texto and "PROTOCOLO EPEC" in texto and PROTOCOLO_EPEC in texto

    # Repetir a emissão não duplica nem reenvia.
    repetido = await _emitir(cliente, tenant_pronto, pedido_epec())
    assert repetido.json()["contingencia"]["status"] == "pendente"
    assert roteador.urls() == [URL_SVC_EVENTO]

    # Transmissão posterior: o mesmo XML assinado, à SEFAZ autorizadora normal.
    transmitido = await cliente.post(
        f"/v1/contingencia/{CHAVE_EPEC}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert transmitido.status_code == 200, transmitido.text
    assert transmitido.json()["autorizado"] is True
    assert transmitido.json()["contingencia"]["status"] == "autorizada"
    (_url, enviado) = roteador.enviados[-1]
    assert _url == URL_NORMAL
    texto_msg = etree.fromstring(enviado).find(".//{*}cteDadosMsg").text
    assert gzip.decompress(base64.b64decode(texto_msg)) == assinado
    await sessao_db.refresh(documento)
    assert documento.protocolo == "152260000000321" and "<cteProc" in documento.xml_autorizado

    autorizado = await cliente.get(
        f"/v1/contingencia/{CHAVE_EPEC}/representacao", headers=tenant_pronto["cabecalho"]
    )
    texto = colapsar(texto_normalizado(autorizado.content))
    assert TEXTO_EPEC_CTE not in texto and "152260000000321" in texto

    # Autorizada não regride e não retransmite.
    de_novo = await cliente.post(
        f"/v1/contingencia/{CHAVE_EPEC}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert de_novo.json()["ja_autorizado"] is True and roteador.enviados[-1][0] == URL_NORMAL
    assert len(roteador.enviados) == 2
    reenvio = await cliente.post(
        f"/v1/contingencia/{CHAVE_EPEC}/epec", headers=tenant_pronto["cabecalho"]
    )
    assert reenvio.status_code == 409 and "O06" in reenvio.json()["detail"]


@pytest.mark.parametrize(
    ("resposta", "aceito"),
    [
        (ret_epec("631"), True),  # duplicidade (§5 N16): o EPEC já estava registrado
        (ret_epec("639"), False),  # EPEC há mais de 168 h sem o CT-e (§6.1.1 O07)
        (ret_epec("135"), False),  # o EPEC é 136 ("não vinculado"), não 135
        (ret_epec(chave_retorno=chave("4", numero=9)), False),  # outra chave
        (ret_epec(tp_amb="1"), False),  # outro ambiente
    ],
    ids=["631", "639", "135", "outra-chave", "outro-tpamb"],
)
async def test_epec_so_conta_registrado_com_136_ou_631_desta_chave_e_ambiente(
    cliente, tenant_pronto, endpoints, roteador: Roteador, resposta: bytes, aceito: bool
) -> None:
    roteador.respostas[URL_SVC_EVENTO] = resposta
    corpo = (await _emitir(cliente, tenant_pronto, pedido_epec())).json()
    assert corpo["contingencia"]["status"] == ("pendente" if aceito else "epec_recusado")
    dacte = await cliente.get(
        f"/v1/contingencia/{CHAVE_EPEC}/representacao", headers=tenant_pronto["cabecalho"]
    )
    if aceito:
        assert dacte.status_code == 200
    else:
        assert dacte.status_code == 409 and dacte.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"


@pytest.mark.parametrize(
    ("falha", "status", "codigo"),
    [
        (TimeoutError("svc fora"), 504, "AUTORIZADOR_INACESSIVEL"),
        (FAULT, 502, "AUTORIZADOR_RECUSOU"),
    ],
    ids=["queda", "soap-fault"],
)
async def test_falha_no_epec_grava_o_cte_e_o_reenvio_registra(
    cliente,
    tenant_pronto,
    endpoints,
    roteador: Roteador,
    sessao_db,
    falha,
    status: int,
    codigo: str,
) -> None:
    roteador.respostas[URL_SVC_EVENTO] = falha
    resposta = await _emitir(cliente, tenant_pronto, pedido_epec())
    assert resposta.status_code == status, resposta.text
    assert resposta.json()["codigo"] == codigo
    assert "/epec" in resposta.json()["proxima_acao"]
    linha = await sessao_db.scalar(
        select(DocumentoContingencia).where(DocumentoContingencia.chave == CHAVE_EPEC)
    )
    assert linha is not None and linha.epec_protocolo is None and linha.status == "pendente"

    roteador.respostas[URL_SVC_EVENTO] = ret_epec("631")
    reenvio = await cliente.post(
        f"/v1/contingencia/{CHAVE_EPEC}/epec", headers=tenant_pronto["cabecalho"]
    )
    assert reenvio.status_code == 200, reenvio.text
    assert reenvio.json()["epec_protocolo"] == PROTOCOLO_EPEC
    assert reenvio.json()["justificativa"] == JUSTIFICATIVA


@pytest.mark.parametrize(
    "corpo",
    [
        cte(chave=CHAVE_EPEC, tipo_emissao="4", data_emissao=EMISSAO.isoformat()),
        cte(chave=chave("1"), justificativa_epec=JUSTIFICATIVA),
        cte(chave=chave("8"), tipo_emissao="8", justificativa_epec=JUSTIFICATIVA),
    ],
    ids=["epec-sem-justificativa", "normal-com-justificativa", "svc-com-justificativa"],
)
async def test_justificativa_do_epec_so_no_epec(cliente, tenant_pronto, roteador, corpo) -> None:
    resposta = await _emitir(cliente, tenant_pronto, corpo)
    assert resposta.status_code == 422 and roteador.enviados == []


async def test_chave_com_outro_tpemis_e_recusada_sem_gravar(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db
) -> None:
    resposta = await _emitir(cliente, tenant_pronto, pedido_epec(chave=chave("1")))
    assert resposta.status_code == 422, resposta.text
    assert "tpEmis da chave" in resposta.text and roteador.enviados == []
    assert await sessao_db.scalar(select(DocumentoContingencia)) is None


async def test_epec_sem_dados_do_tomador_nao_emite(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db
) -> None:
    """Tomador remetente (`toma3/toma` 0) sem o grupo `rem` no CT-e: o EPEC não tem UF nem documento dele."""
    resposta = await _emitir(cliente, tenant_pronto, pedido_epec(papel_tomador="0"))
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO" and "toma 0" in resposta.json()["detail"]
    assert roteador.enviados == []
    assert await sessao_db.scalar(select(FiscalDocument)) is None


async def test_epec_com_tomador_outros_leva_o_toma4(
    cliente, tenant_pronto, endpoints, roteador: Roteador
) -> None:
    roteador.respostas[URL_SVC_EVENTO] = ret_epec()
    tomador = parte(nome="TOMADOR SP", cnpj="11444777000161", uf="SP", municipio_ibge="3550308")
    resposta = await _emitir(
        cliente, tenant_pronto, pedido_epec(papel_tomador="4", destinatario=tomador)
    )
    assert resposta.status_code == 200, resposta.text
    epec = _evento_enviado(roteador).find(f".//{{{NS}}}evEPECCTe")
    assert epec.findtext(f"{{{NS}}}toma4/{{{NS}}}toma") == "4"
    assert epec.findtext(f"{{{NS}}}toma4/{{{NS}}}CNPJ") == "11444777000161"
    assert epec.findtext(f"{{{NS}}}toma4/{{{NS}}}UF") == "SP"


# ----------------------------------------------------------------- transmissão posterior do EPEC (A-c1)


async def _epec_registrado(cliente, tenant_pronto, roteador: Roteador) -> None:
    roteador.respostas[URL_SVC_EVENTO] = ret_epec()
    assert (await _emitir(cliente, tenant_pronto, pedido_epec())).status_code == 200


@pytest.mark.parametrize(
    ("resposta", "status", "proxima"),
    [
        (ret_cte(CHAVE_EPEC, "204"), "sem_confirmacao", "documento=cte"),
        (ret_cte(CHAVE_EPEC, "641"), "rejeitada", None),
        (ret_cte(chave("4", numero=9)), "rejeitada", None),  # protocolo de outra chave
        (ret_cte(CHAVE_EPEC, tp_amb="1"), "rejeitada", None),  # protocolo de outro ambiente
    ],
    ids=["204-duplicidade", "641-rejeicao", "outra-chave", "outro-tpamb"],
)
async def test_transmissao_posterior_do_epec_so_autoriza_com_o_protocolo_desta_chave(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db, resposta, status, proxima
) -> None:
    await _epec_registrado(cliente, tenant_pronto, roteador)
    roteador.respostas[URL_NORMAL] = resposta
    transmitido = await cliente.post(
        f"/v1/contingencia/{CHAVE_EPEC}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert transmitido.status_code == 200, transmitido.text
    corpo = transmitido.json()
    assert corpo["autorizado"] is False and corpo["contingencia"]["status"] == status
    if proxima is None:
        assert corpo["proxima_acao"] is None
    else:
        assert f"GET /v1/transportes/consulta?{proxima}&chave={CHAVE_EPEC}" in corpo["proxima_acao"]
    documento = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.chave == CHAVE_EPEC)
    )
    assert documento.protocolo is None and documento.xml_autorizado is None


# ------------------------------------------------------------------------------------------- SVC (57 e 67)


async def test_cte_na_svc_da_uf_autoriza_na_svc_e_nao_transmite_depois(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db
) -> None:
    roteador.respostas[URL_SVC_STATUS] = ret_status("113")
    roteador.respostas[URL_SVC_RECEPCAO] = ret_cte(CHAVE_SVC)

    resposta = await _emitir(
        cliente,
        tenant_pronto,
        cte(chave=CHAVE_SVC, tipo_emissao="8", data_emissao=EMISSAO.isoformat()),
    )

    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert corpo["autorizado"] is True and corpo["protocolo"] == "152260000000321"
    assert roteador.urls() == [URL_SVC_STATUS, URL_SVC_RECEPCAO], "status da SVC antes da recepção"
    cont = corpo["contingencia"]
    assert (cont["modalidade"], cont["autorizador"], cont["status"]) == (
        "SVC-SP",
        "SVC-SP",
        "autorizada",
    )
    assert cont["prazo_transmissao"] is None and AUTORIZADOR_DA_SVC["SVC-SP"] == "SVSP"
    status_enviado = etree.fromstring(roteador.enviados[0][1])
    assert status_enviado.findtext(f".//{{{NS}}}cUF") == "52"
    documento = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.chave == CHAVE_SVC)
    )
    raiz = etree.fromstring(documento.xml_assinado.encode())
    assert raiz.findtext(f".//{{{NS}}}ide/{{{NS}}}tpEmis") == "8"
    assert "&sign=" not in raiz.findtext(f".//{{{NS}}}qrCodCTe"), "SVC não leva sign (G216)"

    transmitir = await cliente.post(
        f"/v1/contingencia/{CHAVE_SVC}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert transmitir.status_code == 409
    assert "MOC CT-e 4.00 §11.2 c) e §11.3.3" in transmitir.json()["detail"]
    dacte = await cliente.get(
        f"/v1/contingencia/{CHAVE_SVC}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert dacte.status_code == 200 and "152260000000321" in colapsar(
        texto_normalizado(dacte.content)
    )
    epec = await cliente.post(
        f"/v1/contingencia/{CHAVE_SVC}/epec", headers=tenant_pronto["cabecalho"]
    )
    assert epec.status_code == 409 and "EPEC só existe" in epec.json()["detail"]
    listados = await cliente.get(
        "/v1/contingencia", params={"modelo": "57"}, headers=tenant_pronto["cabecalho"]
    )
    assert [item["chave"] for item in listados.json()] == [CHAVE_SVC]


async def test_cteos_na_svc_autoriza_e_imprime_o_dacte_os(
    cliente, tenant_pronto, endpoints, roteador: Roteador
) -> None:
    roteador.respostas[URL_SVC_STATUS] = ret_status("113")
    roteador.respostas[URL_SVC_OS] = cteos_comum.ret_cteos(chave=CHAVE_SVC_OS)
    pedido = cteos_comum.pedido(chave=CHAVE_SVC_OS, tipo_emissao="8")

    resposta = await _emitir(cliente, tenant_pronto, pedido, "/v1/transportes/cte-os/emitir")

    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert corpo["autorizado"] is True
    assert (
        corpo["contingencia"]["modelo"] == "67" and corpo["contingencia"]["status"] == "autorizada"
    )
    assert roteador.urls() == [URL_SVC_STATUS, URL_SVC_OS]
    dacte = await cliente.get(
        f"/v1/contingencia/{CHAVE_SVC_OS}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert dacte.status_code == 200 and dacte.content.startswith(b"%PDF")


async def test_cteos_nao_tem_epec(cliente, tenant_pronto, roteador: Roteador) -> None:
    """N/A com fonte (MOC CT-e 4.00 §11.3.4, "Apenas modelo 57"): recusado na borda, sem tocar a rede."""
    pedido = cteos_comum.pedido(chave=chave("4", modelo="67"), tipo_emissao="4")
    resposta = await _emitir(cliente, tenant_pronto, pedido, "/v1/transportes/cte-os/emitir")
    assert resposta.status_code == 422 and roteador.enviados == []


async def test_svc_de_outra_uf_e_recusada_antes_da_rede(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db
) -> None:
    resposta = await _emitir(
        cliente,
        tenant_pronto,
        cte(chave=chave("7"), tipo_emissao="7", data_emissao=EMISSAO.isoformat()),
    )
    assert resposta.status_code == 422, resposta.text
    assert "a UF GO usa a SVC-SP (tpEmis 8)" in resposta.json()["detail"]
    assert roteador.enviados == [] and await sessao_db.scalar(select(FiscalDocument)) is None


@pytest.mark.parametrize(
    ("status", "codigo"),
    [
        (ret_status("114"), "AUTORIZADOR_RECUSOU"),  # SVC desabilitada pela SEFAZ de origem (M05)
        (ret_status("107"), "AUTORIZADOR_RECUSOU"),  # em operação, mas não ativada para a UF
        (FAULT, "AUTORIZADOR_RECUSOU"),
        (TimeoutError("svc fora"), "AUTORIZADOR_INACESSIVEL"),
    ],
    ids=["114", "107", "soap-fault", "queda"],
)
async def test_svc_sem_113_nao_emite_nada(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db, status, codigo: str
) -> None:
    roteador.respostas[URL_SVC_STATUS] = status
    resposta = await _emitir(
        cliente,
        tenant_pronto,
        cte(chave=CHAVE_SVC, tipo_emissao="8", data_emissao=EMISSAO.isoformat()),
    )
    assert resposta.json()["codigo"] == codigo, resposta.text
    assert roteador.urls() == [URL_SVC_STATUS]
    assert await sessao_db.scalar(select(FiscalDocument)) is None


async def test_svc_com_circuito_aberto_nao_chama(
    cliente, tenant_pronto, endpoints, roteador: Roteador
) -> None:
    for chave_circuito in ("sefaz:SVC-SP:status", "sefaz:SVC-SP:cte"):
        circuito = registro_padrao.obter(chave_circuito)
        for _ in range(circuito.limite_falhas):
            circuito.registrar_falha()
        resposta = await _emitir(
            cliente,
            tenant_pronto,
            cte(chave=CHAVE_SVC, tipo_emissao="8", data_emissao=EMISSAO.isoformat()),
        )
        assert resposta.status_code == 504 and "circuito aberto para" in resposta.json()["detail"]
        registro_padrao.resetar()
        roteador.respostas[URL_SVC_STATUS] = ret_status("113")
    assert roteador.urls() == [URL_SVC_STATUS], "com o circuito da recepção aberto, só o status sai"


async def test_svc_sem_endpoint_e_501(cliente, tenant_pronto, roteador: Roteador) -> None:
    resposta = await _emitir(
        cliente,
        tenant_pronto,
        cte(chave=CHAVE_SVC, tipo_emissao="8", data_emissao=EMISSAO.isoformat()),
    )
    assert resposta.status_code == 501 and "SVC-SP (SVSP)" in resposta.json()["detail"]
    assert roteador.enviados == []


@pytest.mark.parametrize(
    ("recepcao", "http", "status"),
    [
        (TimeoutError("svc caiu"), 504, "sem_confirmacao"),
        (ret_cte(CHAVE_SVC, "516"), 200, "rejeitada"),
    ],
    ids=["queda", "rejeicao"],
)
async def test_svc_queda_e_rejeicao_ficam_na_linha(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db, recepcao, http, status
) -> None:
    roteador.respostas[URL_SVC_STATUS] = ret_status("113")
    roteador.respostas[URL_SVC_RECEPCAO] = recepcao
    resposta = await _emitir(
        cliente,
        tenant_pronto,
        cte(chave=CHAVE_SVC, tipo_emissao="8", data_emissao=EMISSAO.isoformat()),
    )
    assert resposta.status_code == http, resposta.text
    linha = await sessao_db.scalar(
        select(DocumentoContingencia).where(DocumentoContingencia.chave == CHAVE_SVC)
    )
    assert linha.status == status and linha.autorizador == "SVC-SP" and linha.tentativas == 1


async def test_autorizacao_com_protocolo_de_outra_chave_nao_vale(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db
) -> None:
    """Protocolo amarrado à chave (A5): `100` com o `protCTe` de outra chave não autoriza nada."""
    roteador.respostas[URL_SVC_STATUS] = ret_status("113")
    roteador.respostas[URL_SVC_RECEPCAO] = ret_cte(chave("8", numero=9))
    resposta = await _emitir(
        cliente,
        tenant_pronto,
        cte(chave=CHAVE_SVC, tipo_emissao="8", data_emissao=EMISSAO.isoformat()),
    )
    assert resposta.status_code == 504 and "desta chave" in resposta.json()["detail"]
    assert await sessao_db.scalar(select(FiscalDocument)) is None


# --------------------------------------------------------------------------------------- /v2 (ONB-043)


@pytest.mark.parametrize(
    ("modelo", "uf", "autorizador", "esperado"),
    [
        (
            "cte",
            "GO",
            "SVC-SP",
            {"4": "contingencia.epec", "7": "contingencia.svc_rs", "8": "contingencia.svc_sp"},
        ),
        ("cteos", "SP", "SVC-RS", {"7": "contingencia.svc_rs", "8": "contingencia.svc_sp"}),
        (
            "cte",
            "ZZ",
            None,
            {"4": "contingencia.epec", "7": "contingencia.svc_rs", "8": "contingencia.svc_sp"},
        ),
    ],
)
async def test_onb_043_contingencia_do_cte_pelo_v2(
    cliente, tenant_pronto, modelo: str, uf: str, autorizador: str | None, esperado: dict
) -> None:
    """ONB-043: "CT-e — EPEC 110113 no SVC e SVC"; o CT-e OS só tem SVC."""
    dados = (
        await cliente.get(
            f"/v2/{modelo}/contingencia", params={"uf": uf}, headers=tenant_pronto["cabecalho"]
        )
    ).json()
    assert dados["autorizador_contingencia"] == autorizador
    assert {m["tpEmis"]: m["capacidade"] for m in dados["modalidades"]} == esperado
    assert all(m["transmite"] and "MOC CT-e 4.00" in m["motivo"] for m in dados["modalidades"])
    rota = "cte-os" if modelo == "cteos" else "cte"
    assert all(f"POST /v1/transportes/{rota}/emitir" in m["no_motor"] for m in dados["modalidades"])
