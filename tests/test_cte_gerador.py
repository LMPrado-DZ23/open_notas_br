"""Gerador de CT-e: gera, assina e valida contra o schema oficial 4.00."""

from __future__ import annotations

import base64
from datetime import datetime
from decimal import Decimal

import pytest
from app.certificates.cofre import CertificadoA1
from app.core.fiscal import FUSO_BRASILIA
from app.cte import ErroCTe, PapelTomador
from app.cte.gerador import DadosCTe, Parte, gerar, gerar_assinado
from app.danfe.comum import (
    TEXTO_CTE_CONTINGENCIA,
    avisos_sem_valor_fiscal,
    linhas_contingencia,
    titulo_contingencia_cte,
)
from app.danfe.cte import extrair_dacte, gerar_dacte
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from lxml import etree

from notasbr.chave import montar_chave
from tests.golden_pdf import colapsar, texto_normalizado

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


DH_CONT = datetime(2026, 11, 26, 11, 0, tzinfo=FUSO_BRASILIA)
JUST = "SEFAZ autorizadora fora do ar"


class TestFormaDeEmissao:
    """tpEmis 1, 2 (off-line) e 7/8 (SVC): o da chave; `dhCont`/`xJust` e `sign` só no off-line (NT CT-e 2026.004
    v1.02 §6: G008/G009, G215/G217; Anexo I G010 e G216)."""

    def test_offline_leva_dhcont_xjust_e_sign_do_certificado_que_assina(self, certificado) -> None:
        chave = _chave("2")
        xml = gerar_assinado(
            dados(chave=chave, tipo_emissao="2", dh_cont=DH_CONT, justificativa=JUST), certificado
        )
        raiz = etree.fromstring(xml)
        ide = raiz.find(f".//{{{NS}}}ide")
        assert ide.findtext(f"{{{NS}}}tpEmis") == "2"
        assert ide.findtext(f"{{{NS}}}dhCont") == "2026-11-26T11:00:00-03:00"
        assert ide.findtext(f"{{{NS}}}xJust") == JUST
        sign = raiz.findtext(f".//{{{NS}}}qrCodCTe").split("&sign=")[1]
        chave_privada, _cadeia = certificado.material_para_assinatura()
        privada = serialization.load_pem_private_key(chave_privada.encode("ascii"), password=None)
        privada.public_key().verify(
            base64.b64decode(sign), chave.encode("ascii"), padding.PKCS1v15(), hashes.SHA1()
        )

    @pytest.mark.parametrize("tp_emis", ["7", "8"])
    def test_svc_sem_sign_nem_dhcont(self, certificado, tp_emis: str) -> None:
        raiz = etree.fromstring(
            gerar_assinado(dados(chave=_chave(tp_emis), tipo_emissao=tp_emis), certificado)
        )
        assert raiz.findtext(f".//{{{NS}}}ide/{{{NS}}}tpEmis") == tp_emis
        assert raiz.find(f".//{{{NS}}}ide/{{{NS}}}dhCont") is None
        assert "&sign=" not in raiz.findtext(f".//{{{NS}}}qrCodCTe")

    @pytest.mark.parametrize(
        ("extra", "mensagem"),
        [
            ({"tipo_emissao": "2"}, "587"),
            ({"tipo_emissao": "2", "dh_cont": DH_CONT}, "587"),
            ({"dh_cont": DH_CONT, "justificativa": JUST}, "586"),
            ({"justificativa": JUST}, "586"),
            (
                {"tipo_emissao": "2", "dh_cont": DH_CONT.replace(hour=13), "justificativa": JUST},
                "588",
            ),
        ],
        ids=["sem-nada", "sem-xjust", "normal-com-dhcont", "normal-com-xjust", "dhcont-depois"],
    )
    def test_regras_do_dhcont_xjust(self, certificado, extra: dict, mensagem: str) -> None:
        chave = _chave(extra.get("tipo_emissao", "1"))
        with pytest.raises(ValueError, match=f"rejeição {mensagem}"):
            gerar_assinado(dados(chave=chave, **extra), certificado)

    def test_dhcont_sem_fuso_e_recusado_sem_typeerror(self, certificado) -> None:
        """O gerador é público: `dhCont` sem fuso não chega a comparar com a emissão (TypeError viraria 500)."""
        sem_fuso = DH_CONT.replace(tzinfo=None)
        with pytest.raises(ValueError, match="dhCont precisa de fuso"):
            gerar_assinado(
                dados(chave=_chave("2"), tipo_emissao="2", dh_cont=sem_fuso, justificativa=JUST),
                certificado,
            )

    def test_epec_e_fsda_nao_sao_emitidos(self, certificado) -> None:
        for tp_emis in ("4", "5"):
            with pytest.raises(ValueError, match=f"tpEmis '{tp_emis}' não é emitido"):
                gerar_assinado(dados(chave=_chave(tp_emis), tipo_emissao=tp_emis), certificado)

    def test_chave_com_outro_tpemis_recusa(self, certificado) -> None:
        with pytest.raises(ValueError, match="tpEmis da chave \\(2\\) diverge"):
            gerar_assinado(dados(chave=_chave("2")), certificado)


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


class TestDacteDaContingencia:
    """O quadro e o aviso do DACTE vêm do `tpEmis` lido do XML, não da presença do `dhCont`."""

    def _dacte(self, certificado, tp_emis: str, ide_extra: str, **extra) -> str:
        """DACTE do CT-e assinado com `ide_extra` acrescentado no fim do `ide` (o leitor não confere ordem)."""
        raiz = etree.fromstring(
            gerar_assinado(dados(chave=_chave(tp_emis), tipo_emissao=tp_emis, **extra), certificado)
        )
        ide = raiz.find(f".//{{{NS}}}ide")
        for pedaco in etree.fromstring(f'<x xmlns="{NS}">{ide_extra}</x>'):
            ide.append(pedaco)
        dh_cont = ide.find(f"{{{NS}}}dhCont")
        if dh_cont is not None and ide_extra == "":
            dh_cont.text = "   "  # dhCont só com espaços: o leitor trata como ausente
        # Como a rota de contingência faz: o documento sem protocolo dentro do `cteProc` (`_embrulhar`).
        proc = etree.Element(f"{{{NS}}}cteProc", nsmap={None: NS}, versao="4.00")
        proc.append(raiz)
        return colapsar(texto_normalizado(gerar_dacte(extrair_dacte(etree.tostring(proc)))))

    def test_svc_com_dhcont_de_terceiro_nao_vira_offline(self, certificado) -> None:
        texto = self._dacte(
            certificado,
            "7",
            "<dhCont>2026-11-26T11:00:00-03:00</dhCont><xJust>texto vindo de terceiro</xJust>",
        )
        assert titulo_contingencia_cte("7") in texto and "texto vindo de terceiro" in texto
        assert titulo_contingencia_cte("2") not in texto

    def test_xjust_sem_dhcont_e_dhcont_so_com_espacos(self, certificado) -> None:
        texto = self._dacte(
            certificado,
            "2",
            "",
            dh_cont=DH_CONT,
            justificativa="justificativa sem data valida",
        )
        # Anexo II §2.3: só o que o XML traz; o dhCont vazio não vira linha nem texto inventado.
        assert titulo_contingencia_cte("2") in texto and "justificativa sem data valida" in texto
        assert "ENTRADA EM CONTINGÊNCIA" not in texto and "não informada" not in texto

    def test_offline_sem_protocolo_em_producao_nao_leva_sem_valor_fiscal(self) -> None:
        """O off-line acompanha a prestação antes da autorização (MOC §11.3.2; NT 2026.004 §6, G008/G009)."""
        assert avisos_sem_valor_fiscal("cte", "1", "", tipo_emissao="2") == [TEXTO_CTE_CONTINGENCIA]
        assert avisos_sem_valor_fiscal("cte", "1", "123", tipo_emissao="2", status="100") == []
        assert avisos_sem_valor_fiscal("cte", "1", "", tipo_emissao="1")[0].startswith(
            "SEM VALOR FISCAL"
        )

    def test_titulo_sem_tpemis(self) -> None:
        assert titulo_contingencia_cte("") == "DADOS DE CONTINGÊNCIA DO XML (tpEmis ausente)"
        assert linhas_contingencia("", "") == []
        assert linhas_contingencia("", "motivo") == [("JUSTIFICATIVA", "motivo")]
        assert linhas_contingencia("2026-11-26T11:00:00-03:00", "") == [
            ("ENTRADA EM CONTINGÊNCIA", "26/11/2026 11:00:00")
        ]
