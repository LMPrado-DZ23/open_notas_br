"""Contingência off-line da NFGas (76): MOC NFGas 1.00g, Visão Geral §11 e §9.2.2; Anexo II §2.4.

Mesmo caminho da NFCom (`tests/test_contingencia_nfcom.py`), pelo núcleo comum: emissão com `tpEmis` 2, `dhCont` e
`xJust`, QR Code com `sign` da chave, nada transmitido, prazo do fim do primeiro dia útil seguinte; transmissão
posterior com a mesma chave; DANFGas com "EMITIDA EM CONTINGÊNCIA" no lugar do protocolo (que é suprimido).
"""

from __future__ import annotations

import base64
from datetime import datetime

import pytest
from app.danfe.comum import TEXTO_SEM_PROTOCOLO, TEXTOS_CONTINGENCIA_FATURA
from app.db.models.contingencia import DocumentoContingencia
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from lxml import etree
from sqlalchemy import select

from tests import nfgas_comum as c
from tests.golden_pdf import texto_normalizado
from tests.idempotencia_comum import com_chave
from tests.verificacao_xmldsig import erros_xsd

NS = f"{{{c.NS}}}"
EMISSAO = "2026-12-11T10:00:00-03:00"
PRAZO = datetime.fromisoformat("2026-12-14T23:59:59-03:00")
JUSTIFICATIVA = "Falha de comunicacao com o autorizador da NFGas"
CONTINGENCIA = {"dh_cont": "2026-12-11T09:30:00-03:00", "justificativa": JUSTIFICATIVA}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfgas(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


def _responder(estado, resposta) -> list[bytes]:
    enviados: list[bytes] = []

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append(corpo)
        if isinstance(resposta, Exception):
            raise resposta
        return resposta(corpo)

    estado["impl"] = responder
    return enviados


async def _offline(cliente, tenant) -> dict:
    resposta = await cliente.post(
        "/v1/nfgas/emitir",
        json={
            "dhEmi": EMISSAO,
            "emitente": c.emitente(),
            "documento": c.documento(),
            "tipo_emissao": "2",
            "contingencia": CONTINGENCIA,
        },
        headers=com_chave(tenant["cabecalho"]),
    )
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def test_offline_gera_sem_transmitir_com_sign_e_prazo(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    enviados = _responder(transporte_falso, AssertionError("não transmite"))

    corpo = await _offline(cliente, tenant)

    assert enviados == []
    chave = corpo["chave"]
    assert chave[34] == "2" and corpo["autorizado"] is False
    assert datetime.fromisoformat(corpo["contingencia"]["prazo_transmissao"]) == PRAZO
    assert "MOC NFGas 1.00g" in corpo["contingencia"]["fonte"]
    linha = (await sessao_db.scalars(select(DocumentoContingencia))).one()
    assert (linha.modelo, linha.tp_emis, linha.status) == ("76", "2", "pendente")
    xml = (await cliente.get(f"/v1/nfgas/{chave}", headers=tenant["cabecalho"])).json()
    assert xml["motivo"].startswith("emitida em contingência")
    from app.db.models.invoice import FiscalDocument

    assinado = (await sessao_db.scalars(select(FiscalDocument))).one().xml_assinado.encode()
    assert erros_xsd(assinado, "nfgas-1.00/nfgas_v1.00.xsd") == []
    raiz = etree.fromstring(assinado)
    assert raiz.findtext(f"{NS}infNFGas/{NS}ide/{NS}xJust") == JUSTIFICATIVA
    qr = raiz.findtext(f"{NS}infNFGasSupl/{NS}qrCodNFGas")
    url, sign = qr.split("&sign=")
    assert url.endswith(f"?chNFGas={chave}&tpAmb=2")
    x509.load_der_x509_certificate(tenant["cert_der"]).public_key().verify(
        base64.b64decode(sign),
        chave.encode(),
        padding.PKCS1v15(),
        hashes.SHA1(),  # nosec B303
    )


async def test_transmissao_posterior_autoriza_com_a_mesma_chave(
    cliente, tenant, transporte_falso
) -> None:
    _responder(transporte_falso, AssertionError("não transmite"))
    chave = (await _offline(cliente, tenant))["chave"]
    enviados = _responder(transporte_falso, lambda corpo: c.ret_nfgas(c.chave_do_envio(corpo)))

    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["autorizado"] is True and c.chave_do_envio(enviados[0]) == chave
    assert resposta.json()["contingencia"]["status"] == "autorizada"


async def test_autorizacao_sem_prova_fica_sem_confirmacao(
    cliente, tenant, transporte_falso
) -> None:
    _responder(transporte_falso, AssertionError("não transmite"))
    chave = (await _offline(cliente, tenant))["chave"]
    _responder(transporte_falso, lambda corpo: c.ret_nfgas("4" * 44))

    corpo = (
        await cliente.post(f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"])
    ).json()

    assert corpo["contingencia"]["status"] == "sem_confirmacao"
    assert corpo["proxima_acao"].endswith(f"POST /v1/nfgas/{chave}/consultar")


async def test_danfgas_em_contingencia_suprime_o_protocolo(
    cliente, tenant, transporte_falso
) -> None:
    _responder(transporte_falso, AssertionError("não transmite"))
    chave = (await _offline(cliente, tenant))["chave"]

    pdf = await cliente.get(f"/v1/contingencia/{chave}/representacao", headers=tenant["cabecalho"])

    assert pdf.status_code == 200, pdf.text
    texto = texto_normalizado(pdf.content)
    # No lugar do protocolo e nos avisos (cabeçalho de cada folha e área de mensagem fiscal).
    assert texto.count(TEXTOS_CONTINGENCIA_FATURA["nfgas"][0]) >= 3
    assert "PROTOCOLO DE AUTORIZAÇÃO: EMITIDA EM CONTINGÊNCIA" in " ".join(texto.split())
    assert TEXTO_SEM_PROTOCOLO not in texto and JUSTIFICATIVA not in texto
