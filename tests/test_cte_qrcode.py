"""QR Code do CT-e (57) e do CT-e OS (67): `infCTeSupl/qrCodCTe`, regra H128 (rejeição 850).

Formato (MOC CT-e 4.00 §9.2.1, emissão normal): `<URL do autorizador>?chCTe=<chave>&tpAmb=<1|2>`. A URL de cada
autorizador e ambiente vem da página oficial da SVRS; a UF -> autorizador vem da página quando ela afirma (MG,
MS, MT, PR, SP, RS) e do catálogo de terceiro (ACBr) nas demais, com a procedência gravada por UF.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from app.certificates.cofre import CertificadoA1
from app.cte import qrcode
from lxml import etree
from scripts import converter_acbr_nfe as acbr
from scripts import extrair_servicos_cte_svrs as svrs

from tests.cteos_comum import CHAVE as CHAVE_OS
from tests.cteos_comum import NS, chave_os, dados

RAIZ = Path(__file__).resolve().parent.parent
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _oficial() -> dict:
    return json.loads(svrs.DESTINO_SERVICOS.read_text(encoding="utf-8"))


class TestTabela:
    def test_arquivo_em_dia_com_as_duas_fontes(self) -> None:
        linhas, _ = acbr.linhas_acbr()
        esperado = acbr.tabela_qrcode(linhas, _oficial())
        assert json.loads(qrcode.ARQUIVO.read_text(encoding="utf-8")) == esperado

    def test_27_ufs_nos_dois_ambientes_com_url_oficial(self) -> None:
        tabela = qrcode._tabela()
        oficial = _oficial()
        urls_oficiais = {
            corpo["qrcode"]
            for registro in oficial["autorizadores"].values()
            for corpo in registro["ambientes"].values()
        }
        assert len(tabela["ufs"]) == 27
        for uf, ambientes in tabela["ufs"].items():
            assert set(ambientes) == {"1", "2"}, uf
            for ambiente, item in ambientes.items():
                assert item["url"] in urls_oficiais
                esperado = oficial["autorizadores"][item["autorizador"]]["ambientes"][ambiente]
                assert item["url"] == esperado["qrcode"]

    def test_procedencia_da_uf_e_declarada(self) -> None:
        ufs = qrcode._tabela()["ufs"]
        oficiais = {uf for uf, a in ufs.items() if a["1"]["procedencia_autorizador"] == "oficial"}
        assert oficiais == {"MG", "MS", "MT", "PR", "RS", "SP"}
        assert ufs["GO"]["1"]["procedencia_autorizador"] == "terceiro"
        assert ufs["GO"]["1"]["autorizador"] == "SVRS"
        # O ACBr chama o autorizador de AP/PE de "SP": é a SEFAZ Virtual SP da página oficial.
        assert ufs["PE"]["2"]["autorizador"] == "SVSP"

    def test_autorizador_sem_correspondencia_fica_fora(self) -> None:
        linhas = [{"uf": "AC", "modelo": "57", "ambiente": "1", "autorizador": "XX"}]
        tabela = acbr.tabela_qrcode(linhas, _oficial())
        assert "AC" not in tabela["ufs"]


class TestMontagem:
    @pytest.mark.parametrize(
        ("uf", "ambiente", "url"),
        [
            ("GO", "2", "https://dfe-portal.svrs.rs.gov.br/cte/qrCode"),
            ("MG", "1", "https://portalcte.fazenda.mg.gov.br/portalcte/sistema/qrcode.xhtml"),
            ("MS", "1", "http://www.dfe.ms.gov.br/cte/qrcode"),
            ("MT", "2", "https://homologacao.sefaz.mt.gov.br/cte/qrcode"),
            ("PR", "1", "http://www.fazenda.pr.gov.br/cte/qrcode"),
            ("SP", "2", "https://homologacao.nfe.fazenda.sp.gov.br/CTeConsulta/qrCode"),
            ("RS", "1", "https://dfe-portal.svrs.rs.gov.br/cte/qrCode"),
        ],
    )
    def test_formato_do_moc_por_autorizador_e_ambiente(self, uf, ambiente, url) -> None:
        texto = qrcode.montar(chave=CHAVE_OS, ambiente=ambiente, uf=uf)
        assert texto == f"{url}?chCTe={CHAVE_OS}&tpAmb={ambiente}"

    def test_uf_sem_url_e_erro_estavel(self, monkeypatch) -> None:
        monkeypatch.setattr(qrcode, "_tabela", lambda: {"ufs": {}})
        with pytest.raises(qrcode.ErroQRCode, match="sem URL de QR Code"):
            qrcode.montar(chave=CHAVE_OS, ambiente="2", uf="GO")

    def test_ambiente_invalido_e_erro(self) -> None:
        with pytest.raises(qrcode.ErroQRCode, match="ambiente"):
            qrcode.montar(chave=CHAVE_OS, ambiente="3", uf="GO")

    def test_forma_de_emissao_nao_emitida_e_recusada(self) -> None:
        """FS-DA (5), off-line (2) e NFF (3) não são emitidos: nada de QR Code para eles."""
        with pytest.raises(qrcode.ErroQRCode, match="tpEmis 5 não é emitido"):
            qrcode.montar(chave=chave_os(tp_emis="5"), ambiente="2", uf="GO")

    @pytest.mark.parametrize("tp_emis", ["1", "7", "8"])
    def test_normal_e_svc_nao_levam_sign(self, tp_emis: str) -> None:
        """Anexo I, G216 (rejeição 854): normal e SVC sem `sign`."""
        assert "&sign=" not in qrcode.montar(chave=chave_os(tp_emis=tp_emis), ambiente="2", uf="GO")
        with pytest.raises(qrcode.ErroQRCode, match="G216"):
            qrcode.montar(chave=chave_os(tp_emis=tp_emis), ambiente="2", uf="GO", sign="YWJj")

    def test_offline_exige_sign(self) -> None:
        """MOC §9.2.2 e NT CT-e 2026.004 §6, G215/H131 (rejeição 853): o off-line leva `sign` no fim da URL."""
        chave = chave_os(tp_emis="2")
        with pytest.raises(qrcode.ErroQRCode, match="G215"):
            qrcode.montar(chave=chave, ambiente="2", uf="GO")
        assert qrcode.montar(chave=chave, ambiente="2", uf="GO", sign="YWJj").endswith(
            f"?chCTe={chave}&tpAmb=2&sign=YWJj"
        )

    def test_sign_vai_em_base64_cru_como_no_exemplo_do_moc(self) -> None:
        """MOC CT-e 4.00 §9.2.2 (p. 84): o exemplo da 3ª parte traz `&sign=` com `+` e `/` do Base64 sem codificar
        ("ZZSKiypy7fkg22MUv6TUh71EI+wLYWr/fUHJy3..."); a NT 2026.004 §6 não muda a forma. O motor segue a fonte."""
        from tests.test_contingencia_regras import MOC_CTE, _texto_pdf

        assert "&sign=ZZSKiypy7fkg22MUv6TUh71EI+wLYWr/fUHJy3" in _texto_pdf(MOC_CTE)
        texto = qrcode.montar(chave=chave_os(tp_emis="2"), ambiente="2", uf="GO", sign="a+b/c==")
        assert texto.endswith("&sign=a+b/c==")

    def test_epec_nao_e_emitido(self) -> None:
        with pytest.raises(qrcode.ErroQRCode, match="tpEmis 4 não é emitido"):
            qrcode.montar(chave=chave_os(tp_emis="4"), ambiente="2", uf="GO", sign="YWJj")

    def test_chave_invalida_recusada(self) -> None:
        with pytest.raises(qrcode.ErroQRCode, match="chave"):
            qrcode.montar(chave="1" * 44, ambiente="2", uf="GO")


def _qr(xml: bytes) -> tuple[etree._Element, list[str]]:
    raiz = etree.fromstring(xml)
    filhos = [etree.QName(filho).localname for filho in raiz]
    return raiz, filhos


class TestNoXmlDoCTeOS:
    def test_infctesupl_entre_infcte_e_assinatura_e_valido_no_xsd(self, certificado) -> None:
        from app.cteos.gerador import gerar_assinado

        raiz, filhos = _qr(gerar_assinado(dados(), certificado))
        assert filhos == ["infCte", "infCTeSupl", "Signature"]
        texto = raiz.findtext(f"{{{NS}}}infCTeSupl/{{{NS}}}qrCodCTe")
        assert texto == f"https://dfe-portal.svrs.rs.gov.br/cte/qrCode?chCTe={CHAVE_OS}&tpAmb=2"

    def test_producao_leva_tpamb_1(self, certificado) -> None:
        from app.cteos.gerador import gerar_assinado

        raiz, _ = _qr(gerar_assinado(dados(ambiente="1"), certificado))
        assert raiz.findtext(f"{{{NS}}}infCTeSupl/{{{NS}}}qrCodCTe").endswith("&tpAmb=1")

    def test_uf_sem_url_recusa_antes_de_assinar(self, monkeypatch) -> None:
        from app.cteos import gerador

        assinaturas: list[object] = []
        monkeypatch.setattr(qrcode, "_tabela", lambda: {"ufs": {}})
        monkeypatch.setattr("app.nfe.assinatura.assinar_nfe", lambda *a: assinaturas.append(a))
        with pytest.raises(ValueError, match="sem URL de QR Code"):
            gerador.gerar_assinado(dados(), object())
        assert assinaturas == []


class TestNoXmlDoCTe57:
    def _dados(self):
        from tests.test_cte_gerador import dados as dados_57

        return dados_57()

    def test_infctesupl_no_cte_57_valido_no_xsd(self, certificado) -> None:
        from app.cte.gerador import gerar_assinado

        dados_57 = self._dados()
        raiz, filhos = _qr(gerar_assinado(dados_57, certificado))
        assert filhos == ["infCte", "infCTeSupl", "Signature"]
        texto = raiz.findtext(f"{{{NS}}}infCTeSupl/{{{NS}}}qrCodCTe")
        assert (
            texto == f"https://dfe-portal.svrs.rs.gov.br/cte/qrCode?chCTe={dados_57.chave}&tpAmb=2"
        )
        assert raiz.find(f"{{{NS_DSIG}}}Signature") is not None

    def test_uf_sem_url_recusa_no_57(self, monkeypatch) -> None:
        from app.cte import gerador

        monkeypatch.setattr(qrcode, "_tabela", lambda: {"ufs": {}})
        with pytest.raises(ValueError, match="sem URL de QR Code"):
            gerador.gerar(self._dados())

    def test_valor_do_57_nao_muda(self, certificado) -> None:
        from app.cte.gerador import gerar_assinado

        raiz, _ = _qr(gerar_assinado(self._dados(), certificado))
        assert Decimal(raiz.findtext(f".//{{{NS}}}vTPrest")) == Decimal("100.00")
