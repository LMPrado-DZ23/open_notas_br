"""Contingência off-line do MDF-e (tpEmis 2) por rota HTTP + PostgreSQL + transporte falso.

MOC MDF-e 3.00b (`sources/oficiais/insumos-2026-12-03/mdfe/manuais/MDFe-MOC-MDF-e-Viso-Geral-Verso-3.0b-Agosto-2022.pdf`):

- §11.1/§11.2: `tpEmis = 2`, "Gerar nova chave de acesso com o tpEmis = 2, mantendo o mesmo cMDF", QR Code com o
  parâmetro `sign`, DAMDFE com "EMISSÃO EM CONTINGÊNCIA", transmissão "assim que superada a dificuldade técnica";
  "deve ser observado o prazo de envio para autorização do MDFe até 168 horas contadas a partir de sua emissão";
  "deve-se manter a mesma chave de acesso";
- §9.2.2: `sign` = "assinatura digital no padrão RSA SHA-1 (Base64) do valor do parâmetro chMDFe ... a partir do
  certificado digital que assina o MDFe";
- Anexo II §2.4: "EMISSÃO EM CONTINGÊNCIA" no "local destinado a impressão do Protocolo de Autorização".
"""

from __future__ import annotations

import base64
import gzip
import re
from datetime import datetime, timedelta

import pytest
from app.contingencia import regras
from app.contingencia.assinatura import ErroAssinaturaChave, assinar_chave
from app.core.fiscal import FUSO_BRASILIA
from app.core.resiliencia import registro_padrao
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.mdfe import qrcode
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding
from lxml import etree
from sqlalchemy import select

from notasbr.chave import montar_chave
from tests.golden_pdf import colapsar, texto_normalizado
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_transporte_schemas import TestMDFeIn

NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
EMISSAO = datetime.now(FUSO_BRASILIA).replace(microsecond=0) - timedelta(hours=1)
CHAVE = montar_chave(
    c_uf="52",
    aamm=f"{EMISSAO:%y%m}",
    cnpj="11222333000181",
    modelo="58",
    serie="1",
    numero="1",
    tp_emis="2",
    c_nf="23456789",
)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


def payload(**extra) -> dict:
    base = TestMDFeIn().base()
    base.update(
        {
            "chave": CHAVE,
            "tipo_emissao": "2",
            "data_emissao": EMISSAO.isoformat(),
        }
    )
    base.update(extra)
    return base


def ret_mdfe(chave: str, cstat: str = "100") -> bytes:
    retorno = (
        f'<retMDFe xmlns="{NS_MDFE}" versao="3.00"><tpAmb>2</tpAmb><cUF>52</cUF><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Autorizado o uso do MDF-e</xMotivo>"
        f'<protMDFe versao="3.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<chMDFe>{chave}</chMDFe><dhRecbto>2026-12-13T10:00:00-03:00</dhRecbto>"
        f"<nProt>958260000000077</nProt><digVal>YWJjZA==</digVal><cStat>{cstat}</cStat>"
        f"<xMotivo>Autorizado o uso do MDF-e</xMotivo></infProt></protMDFe></retMDFe>"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f"{retorno}</soap:Body></soap:Envelope>"
    ).encode()


@pytest.fixture
async def endpoint_mdfe(sessao_db):
    sessao_db.add(
        WebserviceSefaz(
            modelo="58",
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.MDFE_RECEPCAO_SINC,
            url="https://mdfe-homologacao.svrs.rs.gov.br/ws/MDFeRecepcaoSinc/MDFeRecepcaoSinc.asmx",
            versao_layout="3.00",
            versao_soap="1.2",
            fonte_url="https://dfe-portal.svrs.rs.gov.br/mdfe/Servicos",
            autorizador="SVRS",
        )
    )
    await sessao_db.commit()


async def test_offline_damdfe_e_transmissao_em_ate_168h_com_a_mesma_chave(
    cliente, tenant_pronto, endpoint_mdfe, transporte_falso, sessao_db
) -> None:
    enviados: list[bytes] = []

    async def captura(*, url, corpo, timeout_s):
        enviados.append(corpo)
        return ret_mdfe(CHAVE)

    transporte_falso["impl"] = captura
    emitido = await cliente.post(
        "/v1/transportes/mdfe/emitir", json=payload(), headers=tenant_pronto["cabecalho"]
    )
    assert emitido.status_code == 200, emitido.text
    corpo = emitido.json()
    assert enviados == [], "a emissão off-line não transmite"
    assert corpo["autorizado"] is False and corpo["protocolo"] is None
    cont = corpo["contingencia"]
    assert cont["modelo"] == "58" and cont["tp_emis"] == "2" and cont["status"] == "pendente"
    assert datetime.fromisoformat(cont["prazo_transmissao"]) == EMISSAO + timedelta(hours=168)
    assert cont["fora_do_prazo"] is False

    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
    assert documento is not None and documento.protocolo is None
    raiz = etree.fromstring(documento.xml_assinado.encode())
    assert raiz.findtext(f".//{{{NS_MDFE}}}ide/{{{NS_MDFE}}}tpEmis") == "2"
    assert raiz.findtext(f".//{{{NS_MDFE}}}ide/{{{NS_MDFE}}}cMDF") == CHAVE[35:43]
    qr = raiz.findtext(f".//{{{NS_MDFE}}}qrCodMDFe")
    assert qr.startswith(f"{qrcode.url_consulta(ambiente='2')}?chMDFe={CHAVE}&tpAmb=2&sign=")
    # O sign verifica com a chave pública do certificado que assinou o MDF-e (RSA-SHA1 da chave de acesso).
    certificado = raiz.findtext(".//{http://www.w3.org/2000/09/xmldsig#}X509Certificate")
    publica = x509.load_der_x509_certificate(base64.b64decode(certificado)).public_key()
    publica.verify(
        base64.b64decode(qr.split("&sign=")[1]),
        CHAVE.encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA1(),
    )

    # DAMDFE em contingência.
    damdfe = await cliente.get(
        f"/v1/contingencia/{CHAVE}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert damdfe.status_code == 200, damdfe.text
    texto = colapsar(texto_normalizado(damdfe.content))
    assert texto.count("EMISSÃO EM CONTINGÊNCIA") >= 2  # destaque e local do protocolo
    assert " ".join(CHAVE[i : i + 4] for i in range(0, 44, 4)) in texto

    # Repetir a emissão não duplica nem transmite.
    repetido = await cliente.post(
        "/v1/transportes/mdfe/emitir", json=payload(), headers=tenant_pronto["cabecalho"]
    )
    assert repetido.status_code == 200
    assert repetido.json()["contingencia"]["status"] == "pendente" and enviados == []

    # Transmissão posterior: o mesmo XML assinado, a mesma chave.
    transmitido = await cliente.post(
        f"/v1/contingencia/{CHAVE}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert transmitido.status_code == 200, transmitido.text
    assert transmitido.json()["autorizado"] is True
    assert transmitido.json()["protocolo"] == "958260000000077"
    (enviado,) = enviados
    texto_msg = etree.fromstring(enviado).find(".//{*}mdfeDadosMsg").text
    assert gzip.decompress(base64.b64decode(texto_msg)) == documento.xml_assinado.encode()
    await sessao_db.refresh(documento)
    assert documento.protocolo == "958260000000077"
    assert "<mdfeProc" in documento.xml_autorizado

    autorizado = await cliente.get(
        f"/v1/contingencia/{CHAVE}/representacao", headers=tenant_pronto["cabecalho"]
    )
    texto = colapsar(texto_normalizado(autorizado.content))
    assert "EMISSÃO EM CONTINGÊNCIA" not in texto and "958260000000077" in texto

    # Depois de autorizado, a repetição da emissão devolve a prova.
    final = await cliente.post(
        "/v1/transportes/mdfe/emitir", json=payload(), headers=tenant_pronto["cabecalho"]
    )
    assert final.json()["autorizado"] is True
    assert final.json()["contingencia"]["status"] == "autorizada"


async def test_chave_com_tpemis_diferente_da_forma_de_emissao_e_recusada(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    from tests.test_transporte_schemas import CHAVE_MDFE

    resposta = await cliente.post(
        "/v1/transportes/mdfe/emitir",
        json=payload(chave=CHAVE_MDFE),
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422, resposta.text
    assert "tpEmis" in resposta.json()["detail"]
    assert await sessao_db.scalar(select(FiscalDocument.id)) is None


async def test_rejeicao_na_transmissao_fica_registrada(
    cliente, tenant_pronto, endpoint_mdfe, transporte_falso
) -> None:
    await cliente.post(
        "/v1/transportes/mdfe/emitir", json=payload(), headers=tenant_pronto["cabecalho"]
    )

    async def rejeita(*, url, corpo, timeout_s):
        return ret_mdfe(CHAVE, cstat="482").replace(b"<nProt>958260000000077</nProt>", b"")

    transporte_falso["impl"] = rejeita
    resposta = await cliente.post(
        f"/v1/contingencia/{CHAVE}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200
    assert resposta.json()["autorizado"] is False
    assert resposta.json()["contingencia"]["status"] == "rejeitada"


def _protocolo_de_outra_chave(corpo: bytes) -> bytes:
    return corpo.replace(CHAVE.encode(), b"5" * 44)


def _protocolo_de_outro_ambiente(corpo: bytes) -> bytes:
    return corpo.replace(b"<infProt><tpAmb>2</tpAmb>", b"<infProt><tpAmb>1</tpAmb>")


def _sem_protocolo(corpo: bytes) -> bytes:
    inicio, fim = corpo.index(b"<protMDFe"), corpo.index(b"</protMDFe>") + len(b"</protMDFe>")
    return corpo[:inicio] + corpo[fim:]


@pytest.mark.parametrize(
    "adulterar",
    [_protocolo_de_outra_chave, _protocolo_de_outro_ambiente, _sem_protocolo],
    ids=["outra-chave", "outro-ambiente", "sem-protocolo"],
)
async def test_protocolo_que_nao_e_deste_documento_nao_autoriza(
    adulterar, cliente, tenant_pronto, endpoint_mdfe, transporte_falso, sessao_db
) -> None:
    await cliente.post(
        "/v1/transportes/mdfe/emitir", json=payload(), headers=tenant_pronto["cabecalho"]
    )

    async def devolve(*, url, corpo, timeout_s):
        return adulterar(ret_mdfe(CHAVE))

    transporte_falso["impl"] = devolve
    resposta = await cliente.post(
        f"/v1/contingencia/{CHAVE}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["autorizado"] is False and resposta.json()["protocolo"] is None
    assert resposta.json()["contingencia"]["status"] != "autorizada"
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == CHAVE))
    await sessao_db.refresh(documento)
    assert documento.protocolo is None and documento.xml_autorizado is None


def test_qr_code_normal_nao_leva_sign_e_contingencia_exige() -> None:
    from tests.test_transporte_schemas import CHAVE_MDFE

    with pytest.raises(qrcode.ErroQRCode, match="F118"):
        qrcode.montar(chave=CHAVE_MDFE, ambiente="2", sign="QUJD")
    with pytest.raises(qrcode.ErroQRCode, match="F117"):
        qrcode.montar(chave=CHAVE, ambiente="2")
    nff = CHAVE[:34] + "3" + CHAVE[35:43]
    from notasbr.chave import calcular_dv

    with pytest.raises(qrcode.ErroQRCode, match="tpEmis 3"):
        qrcode.montar(chave=nff + calcular_dv(nff), ambiente="2", sign="QUJD")


def test_sign_vai_em_base64_cru_como_no_exemplo_do_moc() -> None:
    """MOC 3.00b §9.2.2 mostra `&sign=` com o Base64 cru (`+`, `/`, `=`) e o XSD (`qrCodMDFe`) aceita `[!-ÿ]`."""
    sign = "ZZSHiypy7fHg22MUv6TUh71EI+wLYWr/fUHJy3PyWnL7d5mzEqtxu6bVbhE7AeNiDTirh1u9gVfC2Hw+Lsno2XNL5FRUc5N="
    url = qrcode.montar(chave=CHAVE, ambiente="2", sign=sign)
    assert url.endswith(f"&sign={sign}") and "%" not in url
    padrao = (
        r"(https?)://.*\?chMDFe=[0-9]{6}[A-Z0-9]{12}[0-9]{26}&tpAmb=[1-2](&sign=[!-ÿ][ -ÿ]*[!-ÿ])?"
    )
    assert re.fullmatch(padrao, url, flags=re.IGNORECASE)


def test_sign_exige_chave_rsa() -> None:
    from app.certificates.cofre import CertificadoA1

    certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
    assert assinar_chave(CHAVE, certificado)

    class CertificadoEC:
        def material_para_assinatura(self) -> tuple[str, list[str]]:
            chave = ec.generate_private_key(ec.SECP256R1())
            pem = chave.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            return pem.decode("ascii"), []

    with pytest.raises(ErroAssinaturaChave, match="RSA"):
        assinar_chave(CHAVE, CertificadoEC())


def test_prazo_do_mdfe_e_168_horas() -> None:
    assert regras.prazo_de("58", "2", EMISSAO) == EMISSAO + timedelta(hours=168)


async def test_offline_com_idempotency_key_prende_o_documento_a_chave(
    cliente, tenant_pronto, endpoint_mdfe, transporte_falso, sessao_db
) -> None:
    from tests.test_transportes_idempotencia import conferir_idempotencia_offline

    await conferir_idempotencia_offline(
        cliente, tenant_pronto, sessao_db, "/v1/transportes/mdfe/emitir", payload()
    )
