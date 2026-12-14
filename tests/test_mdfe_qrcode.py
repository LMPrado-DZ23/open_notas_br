"""QR Code do MDF-e (58): `infMDFeSupl/qrCodMDFe`, regras F114 a F119 do Anexo I do MOC 3.00b.

Formato (MOC MDF-e 3.00b §9.2.1, emissão normal): `<URL do Portal Nacional>?chMDFe=<chave>&tpAmb=<1|2>`, sem
`sign` (F118). A URL é a da linha "QR Code" da página oficial de serviços do MDF-e (a mesma nos dois ambientes).
Contingência (tpEmis 2) exige `sign` (F117/F119): sem ele o QR Code é recusado antes de assinar; com o certificado,
`gerar_assinado` produz o `sign` (fluxo completo em `tests/test_contingencia_mdfe.py`).
"""

from __future__ import annotations

import json

import pytest
from app.certificates.cofre import CertificadoA1
from app.mdfe import qrcode, validar
from app.mdfe.gerador import gerar, gerar_assinado
from lxml import etree
from scripts import extrair_servicos_svrs as svrs

from notasbr.chave import montar_chave
from tests.test_mdfe_gerador import NS, NS_DSIG, dados

URL_PAGINA = "https://dfe-portal.svrs.rs.gov.br/mdfe/qrCode"


def _chave(*, tp_emis: str = "1", modelo: str = "58") -> str:
    return montar_chave(
        c_uf="52",
        aamm="2611",
        cnpj="11222333000181",
        modelo=modelo,
        serie="1",
        numero="1",
        tp_emis=tp_emis,
        c_nf="23456789",
    )


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


class TestMontagem:
    @pytest.mark.parametrize("ambiente", ["1", "2"])
    def test_formato_do_moc_com_a_url_da_pagina_oficial(self, ambiente) -> None:
        chave = _chave()
        assert qrcode.montar(chave=chave, ambiente=ambiente) == (
            f"{URL_PAGINA}?chMDFe={chave}&tpAmb={ambiente}"
        )

    def test_url_vem_do_dado_extraido_da_pagina(self) -> None:
        dado = json.loads(svrs.MDFE.destino_servicos.read_text(encoding="utf-8"))
        for ambiente in ("1", "2"):
            esperado = dado["autorizadores"]["SVRS"]["ambientes"][ambiente]["qrcode"]
            assert qrcode.url_consulta(ambiente=ambiente) == esperado == URL_PAGINA
        assert svrs.MDFE.destino_servicos == qrcode.ARQUIVO

    def test_ambiente_invalido_e_erro(self) -> None:
        with pytest.raises(qrcode.ErroQRCode, match="ambiente"):
            qrcode.montar(chave=_chave(), ambiente="3")

    def test_contingencia_sem_sign_recusada(self) -> None:
        """tpEmis 2 (contingência) exige `sign` (F117/F119): sem ele, nada de QR Code."""
        with pytest.raises(qrcode.ErroQRCode, match="contingência"):
            qrcode.montar(chave=_chave(tp_emis="2"), ambiente="2")

    def test_chave_invalida_recusada(self) -> None:
        with pytest.raises(qrcode.ErroQRCode, match="chave de acesso inválida"):
            qrcode.montar(chave="1" * 44, ambiente="2")

    def test_chave_de_outro_modelo_recusada(self) -> None:
        with pytest.raises(qrcode.ErroQRCode, match="modelo 58"):
            qrcode.montar(chave=_chave(modelo="57"), ambiente="2")


class TestNoXml:
    def test_infmdfesupl_entre_infmdfe_e_assinatura_e_valido_no_xsd(self, certificado) -> None:
        xml = gerar_assinado(dados(), certificado)
        validar(xml)
        raiz = etree.fromstring(xml)
        assert [etree.QName(filho).localname for filho in raiz] == [
            "infMDFe",
            "infMDFeSupl",
            "Signature",
        ]
        texto = raiz.findtext(f"{{{NS}}}infMDFeSupl/{{{NS}}}qrCodMDFe")
        assert texto == f"{URL_PAGINA}?chMDFe={dados().chave}&tpAmb=2"
        assert raiz.findtext(f"{{{NS}}}infMDFe/{{{NS}}}ide/{{{NS}}}tpAmb") == "2"
        assert raiz.find(f"{{{NS_DSIG}}}Signature") is not None

    def test_sem_sign_na_emissao_normal(self, certificado) -> None:
        """Regra F118 (rejeição 488): emissão normal não leva `sign`."""
        raiz = etree.fromstring(gerar_assinado(dados(), certificado))
        assert "sign=" not in raiz.findtext(f"{{{NS}}}infMDFeSupl/{{{NS}}}qrCodMDFe")

    def test_qrcode_fora_do_infmdfe_nao_entra_no_digest(self, certificado) -> None:
        """A referência assinada é o `Id` de `infMDFe`; o grupo suplementar fica fora dele."""
        raiz = etree.fromstring(gerar_assinado(dados(), certificado))
        referencia = raiz.find(f".//{{{NS_DSIG}}}Reference").get("URI")
        assert referencia == f"#MDFe{dados().chave}"

    def test_chave_de_contingencia_sem_a_forma_de_emissao_recusa_antes_de_assinar(
        self, monkeypatch
    ) -> None:
        from app.mdfe import gerador

        assinaturas: list[object] = []
        monkeypatch.setattr("app.nfe.assinatura.assinar_nfe", lambda *a: assinaturas.append(a))
        chave = _chave(tp_emis="2")
        with pytest.raises(ValueError, match="tpEmis da chave"):
            gerador.gerar_assinado(dados(chave=chave), object())
        assert assinaturas == []

    def test_gerar_sem_assinar_ja_traz_o_grupo(self) -> None:
        raiz = etree.fromstring(etree.tostring(gerar(dados())))
        assert raiz.find(f"{{{NS}}}infMDFeSupl/{{{NS}}}qrCodMDFe") is not None
