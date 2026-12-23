"""A validade do certificado é a da data do documento, e a assinatura tem de cobrir o que se lê.

O A1 vale um ano; a nota é guardada por mais tempo e pode ser reconciliada depois de o certificado vencer. Comparar com o
relógio de hoje recusava documento autêntico na auditoria (ASSIN-004) e na reconciliação (`verificar_nfeproc`).
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta

import pytest
from app.certificates.cofre import CertificadoA1
from app.core import xmldsig_sha1
from app.db.models.invoice import FiscalDocument
from app.nfe import reconciliacao
from app.nfe.assinatura import assinar_nfe
from app.nfe.nfeproc_verificacao import NfeProcInvalido, verificar_nfeproc
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import NoEncryption, pkcs12
from lxml import etree

from notasbr import Severidade, auditar_bytes
from notasbr.xmldsig import instante_do_documento
from tests.construir import cte, nfe
from tests.icp_sintetica import PADRAO
from tests.nfe_comum import NS
from tests.test_nfe_consulta import TransporteResposta
from tests.test_seguranca_xml_hostil import _procnfe_assinado

DSIG = "{http://www.w3.org/2000/09/xmldsig#}"
RECEBIDO = "2026-12-02T10:00:01-03:00"


def certificado(inicio: datetime, fim: datetime) -> CertificadoA1:
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    dias = (fim - datetime.now(UTC)).days
    folha = PADRAO.titular(chave, inicio=inicio, dias_validade=dias)
    return CertificadoA1.de_pfx(
        pkcs12.serialize_key_and_certificates(b"t", chave, folha, None, NoEncryption())
    )


def em_volta_de(instante: str) -> dict[str, CertificadoA1]:
    quando = datetime.fromisoformat(instante)
    agora = datetime.now(UTC)
    return {
        "vencido_hoje": certificado(quando - timedelta(days=30), agora - timedelta(days=1)),
        "ainda_nao_vigente": certificado(quando + timedelta(days=1), agora + timedelta(days=90)),
        "vencido_na_emissao": certificado(quando - timedelta(days=400), quando - timedelta(days=9)),
    }


def assinado(documento: bytes, material: CertificadoA1, corpo: str = "NFe") -> bytes:
    raiz = etree.fromstring(documento)
    for antiga in raiz.findall(f".//{DSIG}Signature"):
        antiga.getparent().remove(antiga)
    no = next(e for e in raiz if etree.QName(e).localname == corpo)
    raiz.replace(no, etree.fromstring(assinar_nfe(etree.tostring(no), material)))
    return etree.tostring(raiz)


def assin_004(xml: bytes) -> tuple[Severidade, str]:
    (achado,) = (a for a in auditar_bytes(xml).achados if a.codigo == "ASSIN-004")
    return achado.severidade, achado.mensagem


# ------------------------------------------------------------------ auditoria
class TestAuditoria:
    @pytest.mark.parametrize("protocolo", [True, False], ids=["dhRecbto", "dhEmi"])
    @pytest.mark.parametrize("modelo", ["nfe", "cte"])
    def test_validade_na_data_do_documento(self, modelo: str, protocolo: bool) -> None:
        gerar, corpo = {"nfe": (nfe, "NFe"), "cte": (cte, "CTe")}[modelo]
        documento = gerar(com_protocolo=protocolo)
        emissao = etree.fromstring(documento).findtext(".//{*}dhEmi")
        certificados = em_volta_de(emissao)

        severidade, mensagem = assin_004(assinado(documento, certificados["vencido_hoje"], corpo))
        assert severidade is Severidade.INFO, mensagem
        for nome in ("ainda_nao_vigente", "vencido_na_emissao"):
            severidade, mensagem = assin_004(assinado(documento, certificados[nome], corpo))
            assert severidade is Severidade.ERRO, nome
            assert mensagem.startswith("certificado fora da validade na data do documento"), nome

    def test_recebimento_vale_mais_que_a_emissao(self) -> None:
        """A1 renovado entre a emissão e o envio: quem autorizou conferiu o certificado no recebimento."""
        documento = nfe(dh_emi="2025-01-10T10:30:00-03:00")
        material = certificado(
            datetime(2025, 1, 14, tzinfo=UTC), datetime.now(UTC) + timedelta(days=9)
        )
        assert assin_004(assinado(documento, material))[0] is Severidade.INFO

    def test_adulterado_continua_sendo_assinatura_que_nao_confere(self) -> None:
        xml = assinado(nfe(), em_volta_de("2025-01-15T10:30:00-03:00")["vencido_hoje"])
        severidade, mensagem = assin_004(xml.replace(b"<vNF>", b"<vNF>1"))
        assert severidade is Severidade.ERRO
        assert mensagem.startswith("assinatura NÃO confere")

    @pytest.mark.parametrize("identificador", [None, "NFe" + "9" * 44], ids=["sem_id", "outro_id"])
    def test_original_escondido_nao_vale_para_o_corpo_lido(self, identificador) -> None:
        material = em_volta_de("2025-01-15T10:30:00-03:00")["vencido_hoje"]
        raiz = etree.fromstring(assinado(nfe(), material))
        original = raiz.find(f".//{{{NS}}}infNFe")
        forjado = copy.deepcopy(original)
        del forjado.attrib["Id"]
        if identificador:
            forjado.set("Id", identificador)
        forjado.find(f".//{{{NS}}}vNF").text = "1.00"
        original.getparent().replace(original, forjado)
        etree.SubElement(raiz, "escondido").append(original)

        severidade, mensagem = assin_004(etree.tostring(raiz))
        assert severidade is Severidade.ERRO
        assert mensagem == "a assinatura confere, mas não cobre o corpo do documento"

    def test_c14n_exclusiva_que_o_xsd_nao_permite(self, monkeypatch) -> None:
        exclusiva = "http://www.w3.org/2001/10/xml-exc-c14n#"
        monkeypatch.setattr(xmldsig_sha1, "C14N", exclusiva)
        monkeypatch.setattr(
            xmldsig_sha1, "_c14n", lambda no: etree.tostring(no, method="c14n", exclusive=True)
        )
        material = em_volta_de("2025-01-15T10:30:00-03:00")["vencido_hoje"]
        severidade, mensagem = assin_004(assinado(nfe(), material))
        assert severidade is Severidade.ERRO
        assert mensagem.startswith("algoritmo fora do leiaute: CanonicalizationMethod")


# ------------------------------------------------------------------ reconciliação
class TestReconciliacao:
    def test_procnfe_na_data_do_recebimento(self) -> None:
        certificados = em_volta_de(RECEBIDO)

        proc, chave = _procnfe_assinado(certificados["vencido_hoje"], recebido=RECEBIDO)
        assert verificar_nfeproc(proc, chave_esperada=chave, tp_amb_esperado="2").chave == chave
        for nome in ("ainda_nao_vigente", "vencido_na_emissao"):
            proc, chave = _procnfe_assinado(certificados[nome], recebido=RECEBIDO)
            with pytest.raises(NfeProcInvalido) as erro:
                verificar_nfeproc(proc, chave_esperada=chave, tp_amb_esperado="2")
            assert erro.value.motivo == "certificado", nome

    async def test_nota_autorizada_e_gravada_mesmo_com_o_a1_ja_vencido(
        self, sessao_db, tenant_id
    ) -> None:
        proc, chave = _procnfe_assinado(em_volta_de(RECEBIDO)["vencido_hoje"], recebido=RECEBIDO)
        raiz = etree.fromstring(proc)
        sessao_db.add(
            FiscalDocument(
                tenant_id=tenant_id,
                tipo_documento="nfe",
                ambiente="homologacao",
                chave=chave,
                numero="1",
                serie="1",
                codigo_status="SEM_CONF",
                xml_assinado=etree.tostring(raiz.find(f"{{{NS}}}NFe")).decode(),
            )
        )
        await sessao_db.commit()
        protocolo = etree.tostring(raiz.find(f"{{{NS}}}protNFe")).decode()
        resposta = (
            f'<retConsSitNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
            f"<cStat>100</cStat><xMotivo>Autorizado o uso da NF-e</xMotivo><cUF>52</cUF>"
            f"<dhRecbto>{RECEBIDO}</dhRecbto><chNFe>{chave}</chNFe>{protocolo}</retConsSitNFe>"
        )

        resultado = await reconciliacao.reconciliar(
            sessao_db,
            tenant_id=tenant_id,
            chave=chave,
            transporte=TransporteResposta(resposta.encode()),
            url="https://homologacao.sefaz.invalida/nfe/ws",
            ambiente="2",
        )

        assert resultado.autorizada is True
        assert resultado.protocolo == "135260000000001"
        assert resultado.xml_autorizado is not None


@pytest.mark.parametrize(
    ("recebimento", "emissao", "esperado"),
    [
        (RECEBIDO, "2026-12-01T00:00:00-03:00", RECEBIDO),
        (None, RECEBIDO, RECEBIDO),
        ("ilegível", RECEBIDO, RECEBIDO),
        (None, None, None),
    ],
)
def test_instante_do_documento(recebimento, emissao, esperado) -> None:
    quando = instante_do_documento(recebimento, emissao)
    assert (quando.isoformat() if quando else None) == esperado
