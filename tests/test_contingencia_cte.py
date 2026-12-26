"""Contingência do CT-e (57) e do CT-e OS (67) por rota HTTP + PostgreSQL + transporte falso.

Fontes (`sources/oficiais/`), conferidas trecho a trecho em `tests/test_contingencia_regras.py`:

- **off-line** (tpEmis 2, CT-e e CT-e OS; NT CT-e 2026.004 v1.02 §6): tpEmis na chave, `dhCont`/`xJust` no `ide`
  (G008/G009, H004/H005), QR Code com `sign` RSA-SHA1 da chave pelo certificado que assina (MOC §9.2.2;
  G215/G217, H131/H133), DACTE/DACTE OS com o quadro da contingência, transmissão posterior com a **mesma
  chave** e o **mesmo XML**; depois de 168 h a autorização sai fora de prazo (150, G103/H077) e continua valendo;
- **SVC-RS/SVC-SP** (tpEmis 7/8; MOC CT-e 4.00 §11.3.3): SVC da UF (mapa oficial; G011) e em operação (`113`,
  §4.6.5 M04) antes de gerar; autorização na própria SVC, sem transmissão posterior;
- **N/A**: EPEC (4) e FS-DA (5) deixaram de ser aceitos (NT 2026.004 §6): recusados na borda e nas regras.

Nada sai da máquina: todo endereço é `.invalido` e o transporte é falso.
"""

from __future__ import annotations

import base64
import gzip
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from app.api.v1 import nfe_emissao, transportes_transmissao
from app.api.v1.transportes_consulta import obter_transporte_consulta
from app.contingencia import cte as contingencia_cte
from app.contingencia.cte import AUTORIZADOR_DA_SVC
from app.core.fiscal import FUSO_BRASILIA
from app.core.resiliencia import registro_padrao
from app.cte import qrcode
from app.danfe.comum import TEXTO_CTE_CONTINGENCIA, TEXTO_SEM_PROTOCOLO, titulo_contingencia_cte
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe.transporte import ErroTransporte
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from lxml import etree
from sqlalchemy import select, update

from notasbr.chave import montar_chave
from tests import cteos_comum
from tests.golden_pdf import colapsar, texto_normalizado
from tests.test_contingencia_nfe import FAULT, Roteador
from tests.test_transporte_schemas import cte

NS = "http://www.portalfiscal.inf.br/cte"
EMISSAO = datetime.now(FUSO_BRASILIA).replace(microsecond=0) - timedelta(hours=1)
#: Emissão off-line de mais de 168 h atrás: a autorização sai fora de prazo (150), não é recusada.
EMISSAO_ANTIGA = EMISSAO - timedelta(hours=200)
JUSTIFICATIVA = "Falha de comunicacao do emitente com a SEFAZ"
URL_NORMAL = "https://cte-homologacao.go.invalido/ws/CTeRecepcaoSincV4"
URL_OS_NORMAL = "https://cte-homologacao.go.invalido/ws/CTeRecepcaoOSV4"
URL_SVSP = "https://homologacao.svsp.invalido/CTeWS/WS/"
URL_SVC_RECEPCAO = URL_SVSP + "CTeRecepcaoSincV4.asmx"
URL_SVC_OS = URL_SVSP + "CTeRecepcaoOSV4.asmx"
URL_SVC_STATUS = URL_SVSP + "CTeStatusServicoV4.asmx"
URL_SVC_CONSULTA = URL_SVSP + "CTeConsultaV4.asmx"
URL_SVC_EVENTO = URL_SVSP + "CTeRecepcaoEventoV4.asmx"
URL_CONSULTA_NORMAL = "https://cte-homologacao.go.invalido/ws/CTeConsultaV4"
URL_EVENTO_NORMAL = "https://cte-homologacao.go.invalido/ws/CTeRecepcaoEventoV4"


def chave(tp_emis: str, *, modelo: str = "57", numero: int = 1, emissao: datetime = EMISSAO) -> str:
    return montar_chave(
        c_uf="52",
        aamm=f"{emissao:%y%m}",
        cnpj="11222333000181",
        modelo=modelo,
        serie="1",
        numero=str(numero),
        tp_emis=tp_emis,
        c_nf="12345678",
    )


CHAVE_OFFLINE = chave("2")
#: O pedido de CT-e OS de `tests.cteos_comum` tem viagem marcada depois de 26/11/2026 12:00: a emissão é essa.
EMISSAO_OS = cteos_comum.EMISSAO
CHAVE_OFFLINE_OS = chave("2", modelo="67", emissao=EMISSAO_OS)
CHAVE_SVC = chave("8")
CHAVE_SVC_OS = chave("8", modelo="67")


def contingencia(emissao: datetime = EMISSAO) -> dict:
    return {
        "dh_cont": (emissao - timedelta(minutes=30)).isoformat(),
        "justificativa": JUSTIFICATIVA,
    }


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


@pytest.fixture
def roteador(transporte_falso, app_teste) -> Iterator[Roteador]:
    rota = Roteador()
    transporte_falso["impl"] = rota
    emissao = app_teste.dependency_overrides[nfe_emissao.obter_transporte]
    app_teste.dependency_overrides[obter_transporte_consulta] = emissao
    yield rota
    del app_teste.dependency_overrides[obter_transporte_consulta]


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
            _linha_ws("67", "GO", ServicoSefaz.CTE_RECEPCAO_OS, URL_OS_NORMAL, "SVRS"),
            _linha_ws("57", "SP", ServicoSefaz.CTE_RECEPCAO_SINC, URL_SVC_RECEPCAO, "SVSP"),
            _linha_ws("57", "SP", ServicoSefaz.CTE_STATUS, URL_SVC_STATUS, "SVSP"),
            _linha_ws("67", "SP", ServicoSefaz.CTE_RECEPCAO_OS, URL_SVC_OS, "SVSP"),
            _linha_ws("67", "SP", ServicoSefaz.CTE_STATUS, URL_SVC_STATUS, "SVSP"),
            *(
                _linha_ws(modelo, uf, servico, url, autorizador)
                for modelo in ("57", "67")
                for uf, servico, url, autorizador in (
                    ("GO", ServicoSefaz.CTE_CONSULTA_PROTOCOLO, URL_CONSULTA_NORMAL, "SVRS"),
                    ("GO", ServicoSefaz.CTE_RECEPCAO_EVENTO, URL_EVENTO_NORMAL, "SVRS"),
                    ("SP", ServicoSefaz.CTE_CONSULTA_PROTOCOLO, URL_SVC_CONSULTA, "SVSP"),
                    ("SP", ServicoSefaz.CTE_RECEPCAO_EVENTO, URL_SVC_EVENTO, "SVSP"),
                )
            ),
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


def pedido_offline(**extra) -> dict:
    base = {
        "chave": CHAVE_OFFLINE,
        "tipo_emissao": "2",
        "contingencia": contingencia(),
        "data_emissao": EMISSAO.isoformat(),
    }
    return cte(**{**base, **extra})


def pedido_offline_os(**extra) -> dict:
    base = {
        "chave": CHAVE_OFFLINE_OS,
        "tipo_emissao": "2",
        "contingencia": contingencia(EMISSAO_OS),
    }
    return cteos_comum.pedido(**{**base, **extra})


async def _emitir(cliente, tenant_pronto, corpo: dict, rota: str = "/v1/transportes/cte/emitir"):
    return await cliente.post(rota, json=corpo, headers=tenant_pronto["cabecalho"])


async def _transmitir(cliente, tenant_pronto, chave_acesso: str):
    return await cliente.post(
        f"/v1/contingencia/{chave_acesso}/transmitir", headers=tenant_pronto["cabecalho"]
    )


async def _impresso(cliente, tenant_pronto, chave_acesso: str) -> str:
    resposta = await cliente.get(
        f"/v1/contingencia/{chave_acesso}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    return colapsar(texto_normalizado(resposta.content))


def _sign_confere(raiz: etree._Element, chave_acesso: str) -> None:
    """O `sign` do QR Code verifica com a chave pública do certificado que assinou (RSA-SHA1 da chave)."""
    qr = raiz.findtext(f".//{{{NS}}}qrCodCTe")
    certificado = raiz.findtext(".//{http://www.w3.org/2000/09/xmldsig#}X509Certificate")
    x509.load_der_x509_certificate(base64.b64decode(certificado)).public_key().verify(
        base64.b64decode(qr.split("&sign=")[1]),
        chave_acesso.encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA1(),
    )


def _cte_enviado(corpo: bytes) -> bytes:
    texto = etree.fromstring(corpo).find(".//{*}cteDadosMsg").text
    return gzip.decompress(base64.b64decode(texto))


# ------------------------------------------------------------------------------------- off-line (57 e 67)


async def test_cte_offline_emite_sem_transmitir_imprime_e_transmite_com_a_mesma_chave(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db
) -> None:
    roteador.respostas[URL_NORMAL] = ret_cte(CHAVE_OFFLINE)

    emitido = await _emitir(cliente, tenant_pronto, pedido_offline())

    assert emitido.status_code == 200, emitido.text
    corpo = emitido.json()
    assert corpo["autorizado"] is False and roteador.enviados == [], "off-line não transmite"
    cont = corpo["contingencia"]
    assert (cont["modelo"], cont["tp_emis"], cont["modalidade"]) == ("57", "2", "off-line")
    assert cont["status"] == "pendente" and cont["justificativa"] == JUSTIFICATIVA
    assert datetime.fromisoformat(cont["dh_cont"]) == EMISSAO - timedelta(minutes=30)
    assert datetime.fromisoformat(cont["prazo_transmissao"]) == EMISSAO + timedelta(hours=168)
    assert (
        "fora de prazo, cStat 150" in cont["prazo_regra"]
        and cont["fonte"] == "NT CT-e 2026.004 v1.02 §6"
    )

    documento = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.chave == CHAVE_OFFLINE)
    )
    assinado = documento.xml_assinado.encode()
    raiz = etree.fromstring(assinado)
    ide = raiz.find(f".//{{{NS}}}ide")
    assert ide.findtext(f"{{{NS}}}tpEmis") == "2"
    assert ide.findtext(f"{{{NS}}}xJust") == JUSTIFICATIVA
    assert datetime.fromisoformat(ide.findtext(f"{{{NS}}}dhCont")) == EMISSAO - timedelta(
        minutes=30
    )
    qr = raiz.findtext(f".//{{{NS}}}qrCodCTe")
    assert qr.startswith(
        f"{qrcode.url_consulta(uf='GO', ambiente='2')}?chCTe={CHAVE_OFFLINE}&tpAmb=2&sign="
    )
    _sign_confere(raiz, CHAVE_OFFLINE)
    acoes = (
        await sessao_db.scalars(
            select(AuditoriaEvento.resultado).where(AuditoriaEvento.recurso_id == CHAVE_OFFLINE)
        )
    ).all()
    assert "contingencia" in acoes

    texto = await _impresso(cliente, tenant_pronto, CHAVE_OFFLINE)
    assert titulo_contingencia_cte("2") in texto and JUSTIFICATIVA in texto
    # Off-line sem protocolo: a expressão da FS-DA que o off-line sucedeu, nunca "SEM VALOR FISCAL".
    assert TEXTO_CTE_CONTINGENCIA in texto
    assert TEXTO_SEM_PROTOCOLO not in texto  # só a marca de homologação; nada de "sem protocolo"

    repetido = await _emitir(cliente, tenant_pronto, pedido_offline())
    assert repetido.json()["contingencia"]["status"] == "pendente" and roteador.enviados == []

    transmitido = await _transmitir(cliente, tenant_pronto, CHAVE_OFFLINE)
    assert transmitido.status_code == 200, transmitido.text
    assert transmitido.json()["autorizado"] is True
    (url, enviado) = roteador.enviados[0]
    assert url == URL_NORMAL and _cte_enviado(enviado) == assinado, "mesma chave, mesmo XML"
    await sessao_db.refresh(documento)
    assert documento.protocolo == "152260000000321" and "<cteProc" in documento.xml_autorizado
    texto = await _impresso(cliente, tenant_pronto, CHAVE_OFFLINE)
    assert "152260000000321" in texto
    assert TEXTO_CTE_CONTINGENCIA not in texto and TEXTO_SEM_PROTOCOLO not in texto

    de_novo = await _transmitir(cliente, tenant_pronto, CHAVE_OFFLINE)
    assert de_novo.json()["ja_autorizado"] is True and len(roteador.enviados) == 1


async def test_cteos_offline_emite_imprime_e_transmite_ao_recepcao_os(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db
) -> None:
    roteador.respostas[URL_OS_NORMAL] = cteos_comum.ret_cteos(chave=CHAVE_OFFLINE_OS)

    emitido = await _emitir(
        cliente, tenant_pronto, pedido_offline_os(), "/v1/transportes/cte-os/emitir"
    )

    assert emitido.status_code == 200, emitido.text
    assert emitido.json()["contingencia"]["modelo"] == "67" and roteador.enviados == []
    documento = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.chave == CHAVE_OFFLINE_OS)
    )
    assinado = documento.xml_assinado.encode()
    raiz = etree.fromstring(assinado)
    assert raiz.findtext(f".//{{{NS}}}ide/{{{NS}}}xJust") == JUSTIFICATIVA
    _sign_confere(raiz, CHAVE_OFFLINE_OS)
    texto = await _impresso(cliente, tenant_pronto, CHAVE_OFFLINE_OS)
    assert titulo_contingencia_cte("2") in texto and JUSTIFICATIVA in texto
    assert TEXTO_CTE_CONTINGENCIA in texto
    assert TEXTO_SEM_PROTOCOLO not in texto  # só a marca de homologação; nada de "sem protocolo"

    transmitido = await _transmitir(cliente, tenant_pronto, CHAVE_OFFLINE_OS)
    assert transmitido.status_code == 200, transmitido.text
    assert transmitido.json()["autorizado"] is True
    texto = await _impresso(cliente, tenant_pronto, CHAVE_OFFLINE_OS)
    assert TEXTO_CTE_CONTINGENCIA not in texto and TEXTO_SEM_PROTOCOLO not in texto
    (url, enviado) = roteador.enviados[0]
    assert url == URL_OS_NORMAL and _cte_enviado(enviado) == assinado
    await sessao_db.refresh(documento)
    assert "<cteOSProc" in documento.xml_autorizado


async def test_offline_depois_de_168h_autoriza_fora_de_prazo(
    cliente, tenant_pronto, endpoints, roteador: Roteador
) -> None:
    """G103/H077: o off-line atrasado não é recusado; a autorização vem com cStat 150 e vale."""
    antiga = chave("2", emissao=EMISSAO_ANTIGA)
    roteador.respostas[URL_NORMAL] = ret_cte(antiga, "150")
    corpo = pedido_offline(
        chave=antiga,
        data_emissao=EMISSAO_ANTIGA.isoformat(),
        contingencia=contingencia(EMISSAO_ANTIGA),
    )
    emitido = (await _emitir(cliente, tenant_pronto, corpo)).json()
    assert emitido["contingencia"]["fora_do_prazo"] is True
    transmitido = (await _transmitir(cliente, tenant_pronto, antiga)).json()
    assert transmitido["autorizado"] is True and transmitido["cstat"] == "150"
    assert transmitido["contingencia"]["status"] == "autorizada"


@pytest.mark.parametrize(
    ("modelo", "resposta", "status", "proxima"),
    [
        ("57", ret_cte(CHAVE_OFFLINE, "204"), "sem_confirmacao", "documento=cte"),
        (
            "67",
            cteos_comum.ret_cteos("204", chave=CHAVE_OFFLINE_OS, com_protocolo=False),
            "sem_confirmacao",
            "documento=cteos",
        ),
        ("57", ret_cte(CHAVE_OFFLINE, "588"), "rejeitada", None),
        ("57", ret_cte(chave("2", numero=9)), "rejeitada", None),  # protocolo de outra chave
        (
            "57",
            ret_cte(CHAVE_OFFLINE, tp_amb="1"),
            "rejeitada",
            None,
        ),  # protocolo de outro ambiente
        (
            "67",
            cteos_comum.ret_cteos(chave=chave("2", modelo="67", numero=9, emissao=EMISSAO_OS)),
            "rejeitada",
            None,
        ),
    ],
    ids=["204-cte", "204-cteos", "588", "outra-chave", "outro-tpamb", "cteos-outra-chave"],
)
async def test_transmissao_posterior_so_autoriza_com_o_protocolo_desta_chave(
    cliente,
    tenant_pronto,
    endpoints,
    roteador: Roteador,
    sessao_db,
    modelo,
    resposta,
    status,
    proxima,
) -> None:
    if modelo == "57":
        chave_acesso, url = CHAVE_OFFLINE, URL_NORMAL
        assert (await _emitir(cliente, tenant_pronto, pedido_offline())).status_code == 200
    else:
        chave_acesso, url = CHAVE_OFFLINE_OS, URL_OS_NORMAL
        rota = "/v1/transportes/cte-os/emitir"
        assert (await _emitir(cliente, tenant_pronto, pedido_offline_os(), rota)).status_code == 200
    roteador.respostas[url] = resposta
    corpo = (await _transmitir(cliente, tenant_pronto, chave_acesso)).json()
    assert corpo["autorizado"] is False and corpo["contingencia"]["status"] == status
    if proxima is None:
        assert corpo["proxima_acao"] is None
    else:
        assert (
            f"GET /v1/transportes/consulta?{proxima}&chave={chave_acesso}" in corpo["proxima_acao"]
        )
    documento = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.chave == chave_acesso)
    )
    assert documento.protocolo is None and documento.xml_autorizado is None


@pytest.mark.parametrize(
    ("corpo", "trecho"),
    [
        (pedido_offline(contingencia=None), "obrigatória com tipo_emissao 2"),
        (cte(chave=chave("1"), contingencia=contingencia()), "só com ele"),
        (cte(chave=CHAVE_SVC, tipo_emissao="8", contingencia=contingencia()), "só com ele"),
        (
            pedido_offline(
                contingencia={
                    "dh_cont": (EMISSAO + timedelta(hours=1)).isoformat(),
                    "justificativa": JUSTIFICATIVA,
                }
            ),
            "588",
        ),
        (pedido_offline(chave=chave("1")), "tpEmis da chave"),
        (
            pedido_offline(
                contingencia={
                    "dh_cont": contingencia()["dh_cont"],
                    "justificativa": "   SEFAZ caiu ok   ",
                }
            ),
            "sem os espaços das pontas",
        ),
    ],
    ids=[
        "offline-sem-dhcont",
        "normal-com-dhcont",
        "svc-com-dhcont",
        "dhcont-depois-da-emissao",
        "chave-tpemis-1",
        "xjust-curto-sem-espacos",
    ],
)
async def test_offline_recusa_dhcont_xjust_fora_da_regra_sem_gravar(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db, corpo, trecho
) -> None:
    resposta = await _emitir(cliente, tenant_pronto, corpo)
    assert resposta.status_code == 422 and trecho in resposta.text, resposta.text
    assert roteador.enviados == [] and await sessao_db.scalar(select(FiscalDocument)) is None


@pytest.mark.parametrize(
    ("rota", "corpo"),
    [
        ("/v1/transportes/cte/emitir", cte(chave=chave("4"), tipo_emissao="4")),
        ("/v1/transportes/cte/emitir", cte(chave=chave("5"), tipo_emissao="5")),
        (
            "/v1/transportes/cte-os/emitir",
            cteos_comum.pedido(chave=chave("4", modelo="67"), tipo_emissao="4"),
        ),
    ],
    ids=["cte-epec", "cte-fsda", "cteos-epec"],
)
async def test_epec_e_fsda_nao_sao_mais_aceitos(
    cliente, tenant_pronto, roteador: Roteador, rota: str, corpo: dict
) -> None:
    """N/A com fonte (NT CT-e 2026.004 v1.02 §6): recusado na borda, sem tocar a rede."""
    resposta = await _emitir(cliente, tenant_pronto, corpo, rota)
    assert resposta.status_code == 422 and roteador.enviados == []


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
    # O tpEmis do XML que foi à SVC é o do pedido e o da chave (posição 35 da chave de acesso).
    enviado = etree.fromstring(_cte_enviado(roteador.enviados[1][1]))
    assert enviado.findtext(f".//{{{NS}}}ide/{{{NS}}}tpEmis") == "8" == CHAVE_SVC_OS[34]
    dacte = await cliente.get(
        f"/v1/contingencia/{CHAVE_SVC_OS}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert dacte.status_code == 200 and dacte.content.startswith(b"%PDF")


@pytest.mark.parametrize(
    ("documento", "rota", "chave_acesso", "url_recepcao"),
    [
        ("cte", "cte", CHAVE_SVC, URL_SVC_RECEPCAO),
        ("cteos", "cte-os", CHAVE_SVC_OS, URL_SVC_OS),
    ],
)
async def test_documento_da_svc_e_consultado_e_cancelado_na_svc(
    cliente,
    tenant_pronto,
    endpoints,
    roteador: Roteador,
    documento,
    rota,
    chave_acesso,
    url_recepcao,
) -> None:
    """Com a SEFAZ de origem fora do ar, quem conhece o documento é a SVC (MOC CT-e 4.00 §4.5.6 e §6.2.1)."""
    pedido = (
        cte(chave=CHAVE_SVC, tipo_emissao="8", data_emissao=EMISSAO.isoformat())
        if documento == "cte"
        else cteos_comum.pedido(chave=CHAVE_SVC_OS, tipo_emissao="8")
    )
    roteador.respostas[URL_SVC_STATUS] = ret_status("113")
    roteador.respostas[url_recepcao] = ErroTransporte("sem resposta")
    caiu = await _emitir(cliente, tenant_pronto, pedido, f"/v1/transportes/{rota}/emitir")
    assert caiu.status_code == 504, caiu.text

    roteador.respostas[URL_SVC_CONSULTA] = cteos_comum.ret_cons_sit(chave=chave_acesso)
    consulta = await cliente.get(
        "/v1/transportes/consulta",
        params={"documento": documento, "chave": chave_acesso, "uf": "GO", "ambiente": "2"},
        headers=tenant_pronto["cabecalho"],
    )
    assert consulta.status_code == 200 and consulta.json()["autorizada"] is True, consulta.text

    roteador.respostas[URL_SVC_EVENTO] = cteos_comum.ret_evento(chave=chave_acesso)
    cancelado = await cliente.post(
        f"/v1/transportes/{rota}/{chave_acesso}/cancelar",
        json={"justificativa": JUSTIFICATIVA},
        headers=tenant_pronto["cabecalho"],
    )
    assert cancelado.status_code in {200, 201} and cancelado.json()["cstat"] == "135", (
        cancelado.text
    )
    assert roteador.urls()[2:] == [URL_SVC_CONSULTA, URL_SVC_EVENTO]


async def test_carta_de_correcao_de_documento_da_svc_vai_ao_autorizador_normal(
    cliente, tenant_pronto, endpoints, roteador: Roteador
) -> None:
    """A SVC só registra EPEC e cancelamento (MOC CT-e 4.00, regra N09, rejeição 530)."""
    roteador.respostas[URL_SVC_STATUS] = ret_status("113")
    roteador.respostas[URL_SVC_RECEPCAO] = ret_cte(CHAVE_SVC)
    await _emitir(
        cliente,
        tenant_pronto,
        cte(chave=CHAVE_SVC, tipo_emissao="8", data_emissao=EMISSAO.isoformat()),
    )
    roteador.respostas[URL_EVENTO_NORMAL] = cteos_comum.ret_evento(chave=CHAVE_SVC, tipo="110110")
    corrigido = await cliente.post(
        f"/v1/transportes/cte/{CHAVE_SVC}/carta-correcao",
        json={"correcoes": [{"grupo": "ide", "campo": "natOp", "valor": "PRESTACAO DE SERVICO"}]},
        headers=tenant_pronto["cabecalho"],
    )
    assert corrigido.json()["cstat"] == "135", corrigido.text
    assert roteador.urls()[-1] == URL_EVENTO_NORMAL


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
    for chave_circuito in ("sefaz:SVC-SP:homologacao:57:status", "sefaz:SVC-SP:homologacao:57:cte"):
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
    """Protocolo amarrado à chave (A5): `100` com o `protCTe` de outra chave não autoriza nada.

    Desde que a reserva é gravada antes da rede (CT-e Simplificado, 2026-12-15), o documento enviado fica como
    `SEM_CONF`, sem protocolo nem `proc`: o autorizador recebeu o documento e o desfecho dele só a consulta diz. A
    repetição não retransmite (antes, sem linha nenhuma, ela reenviaria às cegas).
    """
    roteador.respostas[URL_SVC_STATUS] = ret_status("113")
    roteador.respostas[URL_SVC_RECEPCAO] = ret_cte(chave("8", numero=9))
    pedido = cte(chave=CHAVE_SVC, tipo_emissao="8", data_emissao=EMISSAO.isoformat())
    resposta = await _emitir(cliente, tenant_pronto, pedido)
    assert resposta.status_code == 504 and "desta chave" in resposta.json()["detail"]
    documento = await sessao_db.scalar(select(FiscalDocument))
    assert documento is not None
    assert (documento.codigo_status, documento.protocolo, documento.xml_autorizado) == (
        "SEM_CONF",
        None,
        None,
    )
    enviados = len(roteador.enviados)
    repetida = await _emitir(cliente, tenant_pronto, pedido)
    assert repetida.status_code == 504 and "consulte a chave" in repetida.json()["proxima_acao"]
    assert len(roteador.enviados) == enviados


# --------------------------------------------------------------------------------------- /v2 (ONB-043)


@pytest.mark.parametrize(
    ("modelo", "uf", "autorizador"),
    [("cte", "GO", "SVC-SP"), ("cteos", "sp", "SVC-RS"), ("cte", "ZZ", None)],
)
async def test_onb_043_contingencia_do_cte_pelo_v2(
    cliente, tenant_pronto, modelo: str, uf: str, autorizador: str | None
) -> None:
    """ONB-043: contingência do CT-e e do CT-e OS — off-line e SVC (o EPEC citado saiu com a NT 2026.004)."""
    dados = (
        await cliente.get(
            f"/v2/{modelo}/contingencia", params={"uf": uf}, headers=tenant_pronto["cabecalho"]
        )
    ).json()
    assert dados["autorizador_contingencia"] == autorizador and dados["uf"] == uf.upper()
    assert {m["tpEmis"]: m["capacidade"] for m in dados["modalidades"]} == {
        "2": "contingencia.offline",
        "7": "contingencia.svc_rs",
        "8": "contingencia.svc_sp",
    }
    assert all(m["transmite"] for m in dados["modalidades"])
    rota = "cte-os" if modelo == "cteos" else "cte"
    assert all(f"POST /v1/transportes/{rota}/emitir" in m["no_motor"] for m in dados["modalidades"])
    offline = next(m for m in dados["modalidades"] if m["tpEmis"] == "2")
    assert offline["motivo"] == "NT CT-e 2026.004 v1.02 §6" and "sign" in offline["no_motor"]


# ----------------------------------------------------------------------- DACTE com o xJust máximo (256)

#: 256 caracteres, o `maxLength` do `xJust` no XSD, em palavras: a quebra de linha do quadro não corta o texto.
XJUST_MAXIMO = ("Falha geral de comunicacao com a SEFAZ autorizadora " * 6)[:256].strip()
XJUST_MAXIMO += "X" * (256 - len(XJUST_MAXIMO))


@pytest.mark.parametrize(
    ("rota", "corpo", "seguinte"),
    [
        (
            "/v1/transportes/cte/emitir",
            pedido_offline(
                contingencia={"dh_cont": contingencia()["dh_cont"], "justificativa": XJUST_MAXIMO}
            ),
            "CARGA E DOCUMENTO ORIGINÁRIO",
        ),
        (
            "/v1/transportes/cte-os/emitir",
            pedido_offline_os(
                contingencia={
                    "dh_cont": contingencia(EMISSAO_OS)["dh_cont"],
                    "justificativa": XJUST_MAXIMO,
                }
            ),
            "TOMADOR/USUÁRIO DO SERVIÇO",
        ),
    ],
    ids=["dacte", "dacte-os"],
)
async def test_quadro_com_xjust_maximo_nao_some_nem_empurra_os_quadros_seguintes(
    cliente, tenant_pronto, endpoints, roteador: Roteador, rota: str, corpo: dict, seguinte: str
) -> None:
    assert len(XJUST_MAXIMO) == 256
    assert (await _emitir(cliente, tenant_pronto, corpo, rota)).status_code == 200
    texto = await _impresso(cliente, tenant_pronto, corpo["chave"])
    assert XJUST_MAXIMO in texto, "a justificativa inteira sai no impresso"
    assert texto.index(titulo_contingencia_cte("2")) < texto.index(seguinte), (
        "o quadro seguinte continua"
    )


@pytest.mark.parametrize(
    ("rota", "corpo"),
    [
        ("/v1/transportes/cte/emitir", pedido_offline()),
        ("/v1/transportes/cte-os/emitir", pedido_offline_os()),
    ],
)
async def test_offline_com_idempotency_key_prende_o_documento_a_chave(
    rota, corpo, cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db
) -> None:
    from tests.test_transportes_idempotencia import conferir_idempotencia_offline

    await conferir_idempotencia_offline(cliente, tenant_pronto, sessao_db, rota, corpo)
    assert roteador.enviados == []


async def _queda_antes_do_envio(
    cliente, tenant_pronto, roteador: Roteador, sessao_db, monkeypatch, corpo: dict
) -> str:
    """O processo morre depois de gravar a reserva e antes de o documento sair. Devolve o XML gravado."""

    async def morre(*_a, **_k):
        raise RuntimeError("processo encerrado")

    with monkeypatch.context() as troca:
        troca.setattr(contingencia_cte, "exigir_svc_em_operacao", morre)
        troca.setattr(transportes_transmissao, "executar", morre)
        with pytest.raises(RuntimeError, match="processo encerrado"):
            await _emitir(cliente, tenant_pronto, corpo)
    assert roteador.enviados == []
    documento = await sessao_db.scalar(
        select(FiscalDocument).execution_options(populate_existing=True)
    )
    assert documento.codigo_status == "SEM_CONF"
    return documento.xml_assinado


async def _vencer_a_reserva(sessao_db) -> None:
    await sessao_db.execute(
        update(FiscalDocument).values(updated_at=datetime.now(UTC) - timedelta(hours=1))
    )
    await sessao_db.commit()


async def _consultar_v1(cliente, tenant_pronto, chave_doc: str):
    resposta = await cliente.get(
        "/v1/transportes/consulta",
        params={"documento": "cte", "chave": chave_doc, "uf": "GO", "ambiente": "2"},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


@pytest.mark.parametrize(
    ("chave_doc", "tp_emis", "consulta", "recepcao"),
    [
        (CHAVE_SVC, "8", URL_SVC_CONSULTA, URL_SVC_RECEPCAO),
        (chave("1"), "1", URL_CONSULTA_NORMAL, URL_NORMAL),
    ],
    ids=["svc", "normal"],
)
async def test_documento_que_nunca_saiu_tem_saida_depois_do_217(
    cliente,
    tenant_pronto,
    endpoints,
    roteador: Roteador,
    sessao_db,
    monkeypatch,
    chave_doc,
    tp_emis,
    consulta,
    recepcao,
) -> None:
    """504 até a consulta dizer que não consta; então o mesmo pedido transmite o mesmo XML, uma vez."""
    corpo = cte(chave=chave_doc, tipo_emissao=tp_emis, data_emissao=EMISSAO.isoformat())
    gravado = await _queda_antes_do_envio(
        cliente, tenant_pronto, roteador, sessao_db, monkeypatch, corpo
    )
    roteador.respostas[consulta] = cteos_comum.ret_cons_sit(
        chave=chave_doc, cstat="217", com_protocolo=False
    )
    roteador.respostas[URL_SVC_STATUS] = ret_status("113")
    roteador.respostas[recepcao] = ret_cte(chave_doc, "100")

    # Com a reserva em vigor, o 217 pode ser de antes da chegada: nada é liberado.
    assert (await _emitir(cliente, tenant_pronto, corpo)).status_code == 409
    assert (await _consultar_v1(cliente, tenant_pronto, chave_doc))["cstat"] == "217"
    await _vencer_a_reserva(sessao_db)
    preso = await _emitir(cliente, tenant_pronto, corpo)
    assert preso.status_code == 504 and "217" in preso.json()["proxima_acao"], preso.text
    assert recepcao not in roteador.urls()

    await _consultar_v1(cliente, tenant_pronto, chave_doc)
    # O que sai é o gravado, não o que este pedido montaria: é dele que a consulta traria a prova.
    emitido = await _emitir(cliente, tenant_pronto, {**corpo, "cfop": "6352"})
    assert emitido.status_code == 200, emitido.text
    assert emitido.json()["autorizado"] is True
    documentos = list(
        await sessao_db.scalars(select(FiscalDocument).execution_options(populate_existing=True))
    )
    assert len(documentos) == 1 and documentos[0].xml_assinado == gravado
    de_novo = await _emitir(cliente, tenant_pronto, corpo)
    assert de_novo.json()["autorizado"] is True
    assert roteador.urls().count(recepcao) == 1


async def test_reenvio_na_svc_usa_a_linha_de_contingencia_que_ja_existe(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db
) -> None:
    """O envio que caiu na rede já tem linha: o reenvio soma a tentativa nela, e a SVC parada devolve tudo ao 217."""
    corpo = cte(chave=CHAVE_SVC, tipo_emissao="8", data_emissao=EMISSAO.isoformat())
    roteador.respostas[URL_SVC_STATUS] = ret_status("113")
    roteador.respostas[URL_SVC_RECEPCAO] = TimeoutError("svc caiu")
    assert (await _emitir(cliente, tenant_pronto, corpo)).status_code == 504
    roteador.respostas[URL_SVC_CONSULTA] = cteos_comum.ret_cons_sit(
        chave=CHAVE_SVC, cstat="217", com_protocolo=False
    )
    await _consultar_v1(cliente, tenant_pronto, CHAVE_SVC)

    roteador.respostas[URL_SVC_STATUS] = ret_status("114")
    parada = await _emitir(cliente, tenant_pronto, corpo)
    assert parada.status_code == 502, parada.text
    documento = await sessao_db.scalar(
        select(FiscalDocument).execution_options(populate_existing=True)
    )
    assert documento.codigo_status == "217", "nada saiu: continua com a saída aberta"

    roteador.respostas[URL_SVC_STATUS] = ret_status("113")
    roteador.respostas[URL_SVC_RECEPCAO] = ret_cte(CHAVE_SVC, "100")
    emitido = await _emitir(cliente, tenant_pronto, corpo)
    assert emitido.status_code == 200 and emitido.json()["autorizado"] is True, emitido.text
    linhas = list(
        await sessao_db.scalars(
            select(DocumentoContingencia).execution_options(populate_existing=True)
        )
    )
    assert [(x.status, x.tentativas) for x in linhas] == [("autorizada", 2)]


async def test_217_em_outro_ambiente_nao_libera_o_reenvio(
    cliente, tenant_pronto, endpoints, roteador: Roteador, sessao_db
) -> None:
    corpo = cte(chave=CHAVE_SVC, tipo_emissao="8", data_emissao=EMISSAO.isoformat())
    roteador.respostas[URL_SVC_STATUS] = ret_status("113")
    roteador.respostas[URL_SVC_RECEPCAO] = TimeoutError("svc caiu")
    assert (await _emitir(cliente, tenant_pronto, corpo)).status_code == 504
    roteador.respostas[URL_SVC_CONSULTA] = cteos_comum.ret_cons_sit(
        chave=CHAVE_SVC, cstat="217", com_protocolo=False
    )
    await _consultar_v1(cliente, tenant_pronto, CHAVE_SVC)
    outro = await _emitir(cliente, tenant_pronto, {**corpo, "ambiente": "producao"})
    assert outro.status_code == 504, outro.text
    assert roteador.urls().count(URL_SVC_RECEPCAO) == 1
