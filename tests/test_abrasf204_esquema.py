"""Errata do XSD ABRASF 2.04 e leitura segura das mensagens.

Prova três coisas sobre a errata: o oficial **não** compila no lxml (o defeito é real), a errata em disco
é reprodutível byte a byte a partir do ZIP oficial versionado, e a única diferença de conteúdo é a
remoção de `minOccurs`/`maxOccurs` do `CompNfse` global.
"""

from __future__ import annotations

import difflib
import hashlib
import zipfile

import pytest
from app.nfse.abrasf204 import esquema
from app.nfse.abrasf204.esquema import NS_NFSE, ErroLeiauteAbrasf, ler_xml, validar
from lxml import etree
from scripts import gerar_errata_abrasf_204 as errata


class TestErrata:
    def test_zip_oficial_confere_com_o_manifesto(self) -> None:
        bruto = errata.ZIP_OFICIAL.read_bytes()
        assert hashlib.sha256(bruto).hexdigest() == errata.SHA256_ZIP
        # MD5 publicado pela ABRASF em "Relação de códigos de hash da NFS-e versão 2.04".
        assert (
            hashlib.md5(bruto, usedforsecurity=False).hexdigest()
            == "2a1efae6faaab4c0a837c9a377d43f31"
        )

    def test_oficial_nao_compila_no_lxml(self, tmp_path) -> None:
        with zipfile.ZipFile(errata.ZIP_OFICIAL) as pacote:
            (tmp_path / "oficial.xsd").write_bytes(pacote.read(errata.NOME_NO_ZIP))
        (tmp_path / "xmldsig-core-schema20020212.xsd").write_bytes(
            errata.XMLDSIG_ORIGEM.read_bytes()
        )
        with pytest.raises(etree.XMLSchemaParseError, match="minOccurs"):
            etree.XMLSchema(etree.parse(str(tmp_path / "oficial.xsd")))

    def test_errata_em_disco_e_reprodutivel(self) -> None:
        for caminho, conteudo in errata.gerar().items():
            assert caminho.read_bytes() == conteudo, caminho.name
        assert errata.main(["--check"]) == 0

    def test_unica_diferenca_e_o_compnfse_global(self) -> None:
        oficial = errata.xsd_oficial().decode("utf-8").splitlines()
        derivado = esquema.SCHEMA.read_bytes().decode("utf-8").splitlines()
        mudancas = [
            linha
            for linha in difflib.unified_diff(oficial, derivado, lineterm="", n=0)
            if linha[:1] in "+-" and not linha.startswith(("+++", "---"))
        ]
        assert mudancas == [
            '-\t<xsd:element name="CompNfse" type="tcCompNfse" ',
            '-\t\tminOccurs="1" maxOccurs="1"/>',
            '+\t<xsd:element name="CompNfse" type="tcCompNfse"/>',
        ]

    def test_errata_compila(self) -> None:
        esquema.validador.cache_clear()
        assert isinstance(esquema.validador(), etree.XMLSchema)


class TestLeitura:
    def test_le_xml_valido(self) -> None:
        assert ler_xml(b"<a/>", contexto="teste").tag == "a"

    def test_recusa_doctype(self) -> None:
        with pytest.raises(ErroLeiauteAbrasf, match="DOCTYPE"):
            ler_xml(b'<!DOCTYPE a [<!ENTITY x "y">]><a>&x;</a>', contexto="teste")

    def test_recusa_xml_grande(self, monkeypatch) -> None:
        monkeypatch.setattr(esquema, "MAX_XML_BYTES", 4)
        with pytest.raises(ErroLeiauteAbrasf, match="excede"):
            ler_xml(b"<abc/>", contexto="teste")

    def test_recusa_malformado(self) -> None:
        with pytest.raises(ErroLeiauteAbrasf, match="malformado"):
            ler_xml(b"<a>", contexto="teste")


class TestValidacao:
    def test_raiz_errada(self) -> None:
        raiz = etree.fromstring(f'<CancelarNfseResposta xmlns="{NS_NFSE}"/>'.encode())
        with pytest.raises(ErroLeiauteAbrasf, match="onde o leiaute exige"):
            validar(raiz, elemento="GerarNfseResposta")

    def test_conteudo_fora_do_xsd(self) -> None:
        raiz = etree.fromstring(f'<GerarNfseResposta xmlns="{NS_NFSE}"/>'.encode())
        with pytest.raises(ErroLeiauteAbrasf, match="fora do XSD"):
            validar(raiz, elemento="GerarNfseResposta")

    def test_valor_recusado_nao_vai_na_mensagem(self) -> None:
        """A mesma regra dos outros modelos (`app.core.erro_seguro`): elemento, regra e linha, sem o valor."""
        raiz = etree.fromstring(
            f'<GerarNfseResposta xmlns="{NS_NFSE}"><ListaMensagemRetorno><MensagemRetorno>'
            f"<Codigo>{'Maria da Silva'}</Codigo><Mensagem>x</Mensagem></MensagemRetorno></ListaMensagemRetorno>"
            "</GerarNfseResposta>".encode()
        )
        with pytest.raises(ErroLeiauteAbrasf) as recusa:
            validar(raiz, elemento="GerarNfseResposta")
        assert "Codigo" in str(recusa.value) and "linha 1" in str(recusa.value)
        assert "Maria" not in str(recusa.value)

    def test_xml_malformado_nao_cita_o_documento(self) -> None:
        with pytest.raises(ErroLeiauteAbrasf) as recusa:
            ler_xml(b"<a>\n&segredo;</a>", contexto="retorno")
        assert "segredo" not in str(recusa.value) and "linha 2" in str(recusa.value)
