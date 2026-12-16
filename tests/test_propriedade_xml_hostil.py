"""Fuzz da leitura de XML externo (`app.core.xml_seguro`, ADR 0013) e do parser da biblioteca (`parse_seguro`).

Propriedades, para entradas geradas:

- **bytes quaisquer** só produzem três desfechos: um elemento, `XMLSyntaxError` (mal formado ou grande demais) ou
  `XmlComDtd`. Nenhuma outra exceção sai da leitura: um `UnicodeDecodeError` ou `ValueError` solto viraria 500
  em quem chama, que só traduz os dois erros do contrato;
- **todo documento com DOCTYPE é recusado**, em qualquer codificação que o documento declare (UTF-8, UTF-16
  com e sem BOM, ISO-8859-1), com ou sem subconjunto interno, entidade interna ou externa;
- **entidade nunca é expandida**: o texto de um elemento lido nunca contém o conteúdo de uma entidade;
- documento bem formado sem DTD é lido e devolve o mesmo texto que foi escrito.
"""

from __future__ import annotations

import pytest
from app.core.xml_seguro import (
    LIMITE_XML_EXTERNO_BYTES,
    XmlComDtd,
    XmlGrandeDemais,
    ler_xml_externo,
)
from hypothesis import example, given, settings
from hypothesis import strategies as st
from lxml import etree

from notasbr.erros import ArquivoGrandeDemais, XmlInvalido
from notasbr.xml_util import parse_seguro

SEGREDO = "conteudo-da-entidade-que-nunca-pode-aparecer"

CODIFICACOES = ["utf-8", "utf-16", "utf-16-le", "utf-16-be", "iso-8859-1"]
#: Declaradas sem BOM, o libxml2 pode não ler estas (no Windows recusa como mal formado, `XMLSyntaxError`, que
#: também é recusa; no Linux lê). Nas outras, a recusa tem de ser **pelo DTD**.
ILEGIVEIS_PELO_LIBXML2 = {"utf-16-le", "utf-16-be"}

#: Texto que cabe em XML 1.0 (sem caracteres de controle nem substitutos) e não tem marcação.
TEXTO_XML = st.text(
    alphabet=st.characters(
        categories=["L", "N", "P", "Zs", "S"], exclude_characters="<>&\"'", max_codepoint=0xFFFD
    ),
    max_size=40,
)

DTDS = st.sampled_from(
    [
        "<!DOCTYPE r>",
        '<!DOCTYPE r SYSTEM "file:///etc/passwd">',
        '<!DOCTYPE r PUBLIC "-//X//Y" "http://169.254.169.254/latest">',
        f'<!DOCTYPE r [<!ENTITY e "{SEGREDO}">]>',
        '<!DOCTYPE r [<!ENTITY e SYSTEM "file:///etc/hostname">]>',
        '<!DOCTYPE r [<!ENTITY % p SYSTEM "http://127.0.0.1/x.dtd"> %p;]>',
        '<!DOCTYPE r [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
        '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>',
    ]
)


def _documento(dtd: str, corpo: str, codificacao: str) -> bytes:
    declaracao = f'<?xml version="1.0" encoding="{codificacao}"?>'
    referencia = "&e;" if "ENTITY e" in dtd else ("&c;" if "ENTITY c" in dtd else "")
    return f"{declaracao}{dtd}<r>{corpo}{referencia}</r>".encode(codificacao)


class TestLerXmlExterno:
    @given(st.binary(max_size=400))
    @example(b"")
    @example(b"\xff\xfe<\x00")
    @example(b'<?xml version="1.0" encoding="ebcdic-cp-us"?><r/>')
    @example(b'<?xml version="1.0" encoding="utf-32"?><r/>')
    def test_bytes_quaisquer_so_tem_tres_desfechos(self, dados: bytes) -> None:
        try:
            raiz = ler_xml_externo(dados)
        except (etree.XMLSyntaxError, XmlComDtd):
            return
        assert isinstance(raiz, etree._Element)
        assert not raiz.getroottree().docinfo.doctype

    @given(DTDS, TEXTO_XML, st.sampled_from(CODIFICACOES))
    def test_doctype_e_recusado_em_toda_codificacao(
        self, dtd: str, corpo: str, codificacao: str
    ) -> None:
        try:
            dados = _documento(dtd, corpo, codificacao)
        except UnicodeEncodeError:
            dados = _documento(dtd, "", codificacao)
        esperado = (
            (XmlComDtd, etree.XMLSyntaxError)
            if codificacao in ILEGIVEIS_PELO_LIBXML2
            else XmlComDtd
        )
        with pytest.raises(esperado):
            ler_xml_externo(dados)

    @given(TEXTO_XML, st.sampled_from(CODIFICACOES))
    def test_documento_sem_dtd_e_lido_com_o_mesmo_texto(self, corpo: str, codificacao: str) -> None:
        try:
            dados = _documento("", corpo, codificacao)
        except UnicodeEncodeError:
            return
        try:
            raiz = ler_xml_externo(dados)
        except etree.XMLSyntaxError:
            # Sem BOM, o libxml2 lê ou recusa conforme a plataforma (Linux lê, Windows recusa). Só essas
            # codificações podem ser recusadas; lida, a regra do mesmo texto vale para todas.
            assert codificacao in ILEGIVEIS_PELO_LIBXML2
            return
        assert (raiz.text or "") == corpo
        assert SEGREDO not in etree.tostring(raiz, encoding="unicode")

    # Cada exemplo aloca 20 MiB: poucos bastam para variar o excesso perto do teto.
    @settings(max_examples=5)
    @given(st.integers(1, 64))
    def test_acima_do_teto_e_recusado_antes_de_ler(self, excesso: int) -> None:
        dados = b"<r>" + b"a" * (LIMITE_XML_EXTERNO_BYTES - 7 + excesso) + b"</r>"
        assert len(dados) > LIMITE_XML_EXTERNO_BYTES
        with pytest.raises(XmlGrandeDemais):
            ler_xml_externo(dados)


class TestParseSeguroDaBiblioteca:
    @given(st.binary(max_size=400))
    @example('<?xml version="1.0" encoding="utf-16-le"?><r/>'.encode("utf-16-le"))
    def test_bytes_quaisquer_so_tem_dois_desfechos(self, dados: bytes) -> None:
        try:
            parse_seguro(dados)
        except (XmlInvalido, ArquivoGrandeDemais):
            return

    @given(DTDS, TEXTO_XML, st.sampled_from(CODIFICACOES))
    def test_doctype_nunca_e_lido(self, dtd: str, corpo: str, codificacao: str) -> None:
        try:
            dados = _documento(dtd, corpo, codificacao)
        except UnicodeEncodeError:
            dados = _documento(dtd, "", codificacao)
        with pytest.raises(XmlInvalido):
            parse_seguro(dados)
