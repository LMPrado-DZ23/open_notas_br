"""Gerador de CT-e: gera, assina e valida contra o schema oficial 4.00."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from app.certificates.cofre import CertificadoA1
from app.cte import ErroCTe, PapelTomador
from app.cte.gerador import DadosCTe, Parte, gerar, gerar_assinado
from lxml import etree

from notasbr.chave import montar_chave

NS = "http://www.portalfiscal.inf.br/cte"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def dados(**extra) -> DadosCTe:
    chave = montar_chave(
        c_uf="52",
        aamm="2611",
        cnpj="11222333000181",
        modelo="57",
        serie="1",
        numero="1",
        tp_emis="1",
        c_nf="12345678",
    )
    base = {
        "numero": 1,
        "serie": 1,
        "chave": chave,
        "emitente": Parte(nome="EMPRESA TESTE", cnpj="11222333000181", ie="123456789"),
        "destinatario": Parte(nome="DESTINO TESTE", cnpj="11222333000181"),
        "papel_tomador": PapelTomador.DESTINATARIO,
        "valor_total": Decimal("100.00"),
        "peso": Decimal("10.00"),
        "produto": "CARGA",
        "data_emissao": datetime(2026, 11, 26, 12, 0),
        "rntrc": "12345678",
        "chaves_documentos": ("52" + "1" * 42,),
        "ambiente": "2",
    }
    base.update(extra)
    return DadosCTe(**base)


class TestGeracao:
    def test_cte_assinado_valida_contra_o_schema(self, certificado) -> None:
        # O teste que importa: o XML sai do gerador, é assinado e o SCHEMA OFICIAL aceita.
        xml = gerar_assinado(dados(), certificado)
        raiz = etree.fromstring(xml)
        assert etree.QName(raiz).localname == "CTe"
        assert raiz.find(f".//{{{NS_DSIG}}}Signature") is not None

    def test_estrutura_minima(self, certificado) -> None:
        raiz = etree.fromstring(gerar_assinado(dados(), certificado))
        inf = raiz.find(f"{{{NS}}}infCte")
        assert inf is not None
        assert inf.get("versao") == "4.00"
        for grupo in ("ide", "emit", "dest", "vPrest", "imp", "infCTeNorm"):
            assert inf.find(f"{{{NS}}}{grupo}") is not None, grupo

    def test_modal_rodoviario_com_rntrc(self, certificado) -> None:
        raiz = etree.fromstring(gerar_assinado(dados(), certificado))
        rntrc = raiz.find(f".//{{{NS}}}infModal/{{{NS}}}rodo/{{{NS}}}RNTRC")
        assert rntrc is not None and rntrc.text == "12345678"


class TestVariantesDeTomador:
    def test_destinatario_usa_toma3(self, certificado) -> None:
        raiz = etree.fromstring(gerar_assinado(dados(), certificado))
        toma3 = raiz.find(f".//{{{NS}}}ide/{{{NS}}}toma3")
        assert toma3 is not None
        assert toma3.find(f"{{{NS}}}toma").text == "3"

    def test_outros_usa_toma4_com_documento(self, certificado) -> None:
        xml = gerar_assinado(dados(papel_tomador=PapelTomador.OUTROS), certificado)
        raiz = etree.fromstring(xml)
        toma4 = raiz.find(f".//{{{NS}}}ide/{{{NS}}}toma4")
        assert toma4 is not None
        assert toma4.find(f"{{{NS}}}CNPJ") is not None


class TestRecusas:
    def test_sem_chave_de_documento_recusa(self, certificado) -> None:
        with pytest.raises(ValueError, match="documento de carga"):
            gerar_assinado(dados(chaves_documentos=()), certificado)

    def test_sem_rntrc_recusa(self, certificado) -> None:
        with pytest.raises(ValueError, match="RNTRC"):
            gerar_assinado(dados(rntrc=""), certificado)

    def test_chave_curta_recusa(self, certificado) -> None:
        with pytest.raises(ValueError, match="44"):
            gerar_assinado(dados(chave="123"), certificado)

    def test_chave_de_modelo_incompativel_recusa(self, certificado) -> None:
        chave_nfe = montar_chave(
            c_uf="52",
            aamm="2611",
            cnpj="11222333000181",
            modelo="55",
            serie="1",
            numero="1",
            tp_emis="1",
            c_nf="12345678",
        )
        with pytest.raises(ValueError, match="modelo 57"):
            gerar_assinado(dados(chave=chave_nfe), certificado)

    def test_numero_divergente_da_chave_recusa(self, certificado) -> None:
        chave_outro_numero = montar_chave(
            c_uf="52",
            aamm="2611",
            cnpj="11222333000181",
            modelo="57",
            serie="1",
            numero="2",
            tp_emis="1",
            c_nf="12345678",
        )
        with pytest.raises(ValueError, match="série/número"):
            gerar_assinado(dados(chave=chave_outro_numero), certificado)

    def test_chave_de_documento_invalida_recusa(self, certificado) -> None:
        with pytest.raises(ValueError, match="documento inválida"):
            gerar_assinado(dados(chaves_documentos=("curta",)), certificado)

    def test_chave_com_digito_verificador_invalido_recusa(self, certificado) -> None:
        chave_invalida = dados().chave[:-1] + ("0" if dados().chave[-1] != "0" else "1")
        with pytest.raises(ValueError, match="verificador"):
            gerar_assinado(dados(chave=chave_invalida), certificado)

    def test_cnpj_divergente_da_chave_recusa(self, certificado) -> None:
        with pytest.raises(ValueError, match="CNPJ"):
            gerar_assinado(
                dados(emitente=Parte(nome="EMPRESA TESTE", cnpj="11444777000161", ie="123456789")),
                certificado,
            )


def _chave(tp_emis: str) -> str:
    return montar_chave(
        c_uf="52",
        aamm="2611",
        cnpj="11222333000181",
        modelo="57",
        serie="1",
        numero="1",
        tp_emis=tp_emis,
        c_nf="12345678",
    )


class TestFormaDeEmissao:
    """tpEmis 1, 4 (EPEC) e 7/8 (SVC): o da chave, sem dhCont/xJust (Anexo I G008), `sign` só no EPEC (G215/G216)."""

    def test_epec_leva_tpemis_e_sign_do_certificado_que_assina(self, certificado) -> None:
        import base64

        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        chave = _chave("4")
        raiz = etree.fromstring(gerar_assinado(dados(chave=chave, tipo_emissao="4"), certificado))
        ide = raiz.find(f".//{{{NS}}}ide")
        assert ide.findtext(f"{{{NS}}}tpEmis") == "4" and ide.find(f"{{{NS}}}dhCont") is None
        sign = raiz.findtext(f".//{{{NS}}}qrCodCTe").split("&sign=")[1]
        chave_privada, _cadeia = certificado.material_para_assinatura()
        from cryptography.hazmat.primitives import serialization

        privada = serialization.load_pem_private_key(chave_privada.encode("ascii"), password=None)
        privada.public_key().verify(
            base64.b64decode(sign), chave.encode("ascii"), padding.PKCS1v15(), hashes.SHA1()
        )

    @pytest.mark.parametrize("tp_emis", ["7", "8"])
    def test_svc_sem_sign(self, certificado, tp_emis: str) -> None:
        raiz = etree.fromstring(
            gerar_assinado(dados(chave=_chave(tp_emis), tipo_emissao=tp_emis), certificado)
        )
        assert raiz.findtext(f".//{{{NS}}}ide/{{{NS}}}tpEmis") == tp_emis
        assert "&sign=" not in raiz.findtext(f".//{{{NS}}}qrCodCTe")

    def test_forma_nao_emitida_recusa(self, certificado) -> None:
        with pytest.raises(ValueError, match="tpEmis '5' não é emitido"):
            gerar_assinado(dados(chave=_chave("5"), tipo_emissao="5"), certificado)

    def test_chave_com_outro_tpemis_recusa(self, certificado) -> None:
        with pytest.raises(ValueError, match="tpEmis da chave \\(4\\) diverge"):
            gerar_assinado(dados(chave=_chave("4")), certificado)


class TestValidacaoIndependente:
    def test_xml_nao_assinado_e_recusado_pelo_schema(self) -> None:
        # Prova por que existe `gerar_assinado`: sem `Signature`, o schema recusa o CT-e.
        raiz = gerar(dados())
        xml = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)
        with pytest.raises(ErroCTe):
            from app.cte import validar

            validar(xml)


class TestAmbiente:
    """`tpAmb` é entrada obrigatória: o mesmo valor vai no `ide` e no QR Code, e nada sai fixo."""

    @pytest.mark.parametrize("ambiente", ["1", "2"])
    def test_ide_e_qrcode_saem_do_ambiente_informado(self, certificado, ambiente) -> None:
        raiz = etree.fromstring(gerar_assinado(dados(ambiente=ambiente), certificado))
        assert raiz.findtext(f"{{{NS}}}infCte/{{{NS}}}ide/{{{NS}}}tpAmb") == ambiente
        qr = raiz.findtext(f"{{{NS}}}infCTeSupl/{{{NS}}}qrCodCTe")
        assert qr is not None and qr.endswith(f"&tpAmb={ambiente}")

    def test_ambiente_e_obrigatorio(self) -> None:
        base = dados()
        campos = {nome: getattr(base, nome) for nome in DadosCTe.__dataclass_fields__}
        del campos["ambiente"]
        with pytest.raises(TypeError, match="ambiente"):
            DadosCTe(**campos)

    @pytest.mark.parametrize("ambiente", ["", "0", "3", "producao", "homologacao", " 1", None, 1])
    def test_ambiente_invalido_recusa_antes_de_montar_e_de_assinar(
        self, certificado, monkeypatch, ambiente
    ) -> None:
        from app.nfe import assinatura

        def nao_assina(*_args, **_kwargs):
            raise AssertionError("assinou um CT-e com ambiente inválido")

        monkeypatch.setattr(assinatura, "assinar_nfe", nao_assina)
        with pytest.raises(ValueError, match="ambiente do CT-e precisa ser '1' ou '2'"):
            gerar_assinado(dados(ambiente=ambiente), certificado)

    def test_ambiente_invalido_vence_os_demais_erros(self) -> None:
        """A recusa de ambiente vem primeiro: nenhum elemento é montado com valor fora do domínio."""
        with pytest.raises(ValueError, match="ambiente do CT-e"):
            gerar(dados(ambiente="9", chave="123"))
