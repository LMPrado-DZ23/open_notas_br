"""DOCTYPE em qualquer codificação (ADR 0013): cada entrada de XML externo recusa DTD pelo documento lido.

A recusa antiga procurava `b"<!DOCTYPE"` nos bytes. Em UTF-16 o mesmo documento vira
`<\\x00!\\x00D\\x00O\\x00...` e a busca não acha nada: o DTD chegava ao parser. Aqui cada porta de entrada
recebe o mesmo documento hostil em UTF-8 **e** em UTF-16 e tem de recusá-lo com o erro do seu domínio —
nunca devolver árvore, nunca vazar `XmlComDtd` (o tipo é conferido exato, não por herança de `ValueError`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from app.core import xml_seguro
from lxml import etree

#: `&x;` vira "100" (autorizado) se o DTD for honrado: é o ataque que a recusa impede.
_HOSTIL = '<?xml version="1.0" encoding="{cod}"?><!DOCTYPE r [<!ENTITY x "100">]><r><cStat>&x;</cStat></r>'
_EXTERNO = '<?xml version="1.0" encoding="{cod}"?><!DOCTYPE r SYSTEM "file:///etc/passwd"><r/>'


def _codificar(modelo: str, codificacao: str) -> bytes:
    # Nome IANA na declaração (`UTF-16LE`); o codec do Python aceita a grafia com hífen.
    declarada = codificacao.upper().replace("-LE", "LE").replace("-BE", "BE")
    return modelo.format(cod=declarada).encode(codificacao)


CODIFICACOES = ["utf-8", "utf-16", "utf-16-le", "utf-16-be"]
MODELOS = {"entidade_interna": _HOSTIL, "dtd_externo": _EXTERNO}


def _entradas() -> list[tuple[str, Callable[[bytes], Any], type[Exception], str]]:
    """(nome, leitura, erro exato esperado, trecho da mensagem)."""
    from app.cte import autorizacao as cte_autorizacao
    from app.cte import consulta_situacao as cte_consulta
    from app.cte import evento_retorno as cte_evento
    from app.cteos import ErroCTeOS, ler_xml
    from app.mdfe import autorizacao as mdfe_autorizacao
    from app.mdfe import consulta_nao_encerrados, evento_retorno
    from app.mdfe import consulta_situacao as mdfe_consulta
    from app.mdfe import dfe as mdfe_dfe
    from app.nfe import (
        consulta,
        dfe,
        epec,
        evento,
        eventos_rtc,
        inutilizacao,
        lote,
        manifestacao,
        recibo,
        retorno,
        soap,
        validacao,
    )
    from app.nfe.validacao import ErroValidacaoNFe
    from app.nfse import drivers_abrasf, signer
    from app.nfse.abrasf204 import esquema
    from app.recebidos import conteudo

    return [
        ("xml_seguro", xml_seguro.ler_xml_externo, xml_seguro.XmlComDtd, "DOCTYPE"),
        (
            "nfe.validacao",
            lambda b: validacao._parse_xml(b, contexto="t"),
            ErroValidacaoNFe,
            "DOCTYPE",
        ),
        ("nfe.soap", soap._ler_resposta, soap.ErroSOAP, "DOCTYPE"),
        ("nfe.consulta", consulta._parse_seguro, ErroValidacaoNFe, "DOCTYPE"),
        ("nfe.dfe", dfe._raiz, ErroValidacaoNFe, "DOCTYPE"),
        ("nfe.epec", epec._raiz, epec.ErroEPEC, "DOCTYPE"),
        ("nfe.evento", evento._raiz_retorno, ErroValidacaoNFe, "DOCTYPE"),
        ("nfe.eventos_rtc", eventos_rtc.interpretar_retorno, eventos_rtc.ErroEventoRTC, "DOCTYPE"),
        ("nfe.inutilizacao", inutilizacao.interpretar_retorno, ErroValidacaoNFe, "DOCTYPE"),
        ("nfe.manifestacao", manifestacao._raiz, ErroValidacaoNFe, "DOCTYPE"),
        ("nfe.recibo", recibo.interpretar_retorno, ErroValidacaoNFe, "DOCTYPE"),
        ("nfe.retorno", retorno.ler, retorno.ErroDeRetorno, "DOCTYPE"),
        ("nfe.lote", lote.interpretar_retorno_status, lote.ErroDeNFe, "DOCTYPE"),
        ("cte.autorizacao", cte_autorizacao._raiz, ErroValidacaoNFe, "DOCTYPE"),
        (
            "cte.consulta",
            lambda b: cte_consulta.interpretar_retorno(b, chave="1" * 44),
            ValueError,
            "DOCTYPE",
        ),
        ("cte.evento", cte_evento._raiz, ErroValidacaoNFe, "DOCTYPE"),
        ("cteos", ler_xml, ErroCTeOS, "DOCTYPE"),
        ("mdfe.autorizacao", mdfe_autorizacao._raiz, ErroValidacaoNFe, "DOCTYPE"),
        (
            "mdfe.nao_encerrados",
            consulta_nao_encerrados.interpretar_retorno,
            consulta_nao_encerrados.ErroConsultaNaoEncerrados,
            "DOCTYPE",
        ),
        (
            "mdfe.consulta",
            lambda b: mdfe_consulta.interpretar_retorno(b, chave="1" * 44),
            ValueError,
            "DOCTYPE",
        ),
        ("mdfe.dfe", mdfe_dfe._raiz, mdfe_dfe.ErroDistribuicao, "DOCTYPE"),
        (
            "mdfe.evento",
            evento_retorno._raiz,
            evento_retorno.ErroRetornoEventoMDFe,
            "DOCTYPE",
        ),
        ("recebidos", conteudo.raiz, conteudo.DocumentoRecebidoInvalido, "DOCTYPE"),
        ("nfse.abrasf", drivers_abrasf.desenvelopar, drivers_abrasf.ErroAbrasf, "DOCTYPE"),
        (
            "nfse.signer",
            lambda b: signer.exigir_documento_integro(b, None, alvo="infNFSe"),  # type: ignore[arg-type]
            signer.ErroAssinatura,
            "DOCTYPE",
        ),
        (
            "nfse.abrasf204",
            lambda b: esquema.ler_xml(b, contexto="t"),
            esquema.ErroLeiauteAbrasf,
            "DOCTYPE",
        ),
    ]


ENTRADAS = _entradas()


@pytest.mark.parametrize("modelo", list(MODELOS))
@pytest.mark.parametrize("codificacao", CODIFICACOES)
@pytest.mark.parametrize("entrada", ENTRADAS, ids=[e[0] for e in ENTRADAS])
def test_entrada_externa_recusa_dtd_em_qualquer_codificacao(entrada, codificacao, modelo) -> None:
    _, ler, erro, trecho = entrada
    dados = _codificar(MODELOS[modelo], codificacao)

    with pytest.raises(Exception) as capturado:
        ler(dados)

    assert type(capturado.value) is erro, repr(capturado.value)
    assert trecho in str(capturado.value)


@pytest.mark.parametrize("codificacao", CODIFICACOES)
def test_utf16_sem_dtd_continua_lido(codificacao) -> None:
    """A recusa é do DTD, não da codificação: o mesmo documento sem DOCTYPE é lido."""
    dados = '<?xml version="1.0" encoding="{cod}"?><r><cStat>100</cStat></r>'
    raiz = xml_seguro.ler_xml_externo(_codificar(dados, codificacao))
    assert raiz.findtext("cStat") == "100"


def test_a_busca_por_bytes_nao_enxerga_o_dtd_em_utf16() -> None:
    """A premissa do teste: o defeito existia. Em UTF-16 o marcador não está nos bytes."""
    dados = _codificar(_HOSTIL, "utf-16")
    assert b"<!DOCTYPE" not in dados.upper()
    with pytest.raises(xml_seguro.XmlComDtd):
        xml_seguro.ler_xml_externo(dados)


@pytest.mark.parametrize(("declarada", "codec"), [("UTF-32", "utf-32"), ("Shift_JIS", "shift_jis")])
def test_codificacao_que_o_expat_nao_le_cai_no_docinfo(declarada, codec) -> None:
    """A sonda não lê UTF-32 nem multibyte asiático; o libxml2 lê, e o `docinfo` do documento recusa."""
    dados = _HOSTIL.format(cod=declarada).encode(codec)
    assert not xml_seguro.declara_doctype(dados)
    with pytest.raises(xml_seguro.XmlComDtd):
        xml_seguro.ler_xml_externo(dados)
    sem_dtd = f'<?xml version="1.0" encoding="{declarada}"?><r/>'.encode(codec)
    assert xml_seguro.ler_xml_externo(sem_dtd).tag == "r"


def test_bomba_de_entidades_e_recusada_como_dtd() -> None:
    """A sonda para no `<!DOCTYPE`: a bomba nem chega ao libxml2 e o erro diz DTD, não "XML inválido"."""
    entidades = '<!ENTITY a0 "lol">' + "".join(
        f'<!ENTITY a{i} "{f"&a{i - 1};" * 10}">' for i in range(1, 10)
    )
    dados = f"<!DOCTYPE r [{entidades}]><r>&a9;</r>".encode("utf-16")
    assert xml_seguro.declara_doctype(dados)
    with pytest.raises(xml_seguro.XmlComDtd):
        xml_seguro.ler_xml_externo(dados)


def test_parser_endurecido_nao_expande_entidade_nem_vai_a_rede() -> None:
    parser = xml_seguro.parser_endurecido()
    raiz = etree.fromstring(_codificar(_HOSTIL, "utf-16"), parser)
    assert raiz.findtext("cStat") in (None, "")  # a entidade não virou "100"
    assert xml_seguro.tem_dtd(raiz)
    assert parser is not xml_seguro.parser_endurecido()


@pytest.mark.parametrize("codificacao", CODIFICACOES)
def test_chave_de_documento_distribuido_com_dtd_nao_e_lida(codificacao) -> None:
    from app.mdfe.dfe import chave_do_xml as chave_mdfe
    from app.nfe.dfe_repositorio import chave_do_xml as chave_nfe

    chave = "1" * 44
    modelo = (
        '<?xml version="1.0" encoding="{cod}"?><!DOCTYPE r [<!ENTITY x "1">]>'
        f'<r xmlns="http://www.portalfiscal.inf.br/mdfe"><chNFe>{chave}</chNFe>'
        f"<chMDFe>{chave}</chMDFe></r>"
    )
    dados = _codificar(modelo, codificacao)
    assert chave_nfe(dados) is None
    assert chave_mdfe(dados) is None
    sem_dtd = _codificar(modelo.replace('<!DOCTYPE r [<!ENTITY x "1">]>', ""), codificacao)
    assert chave_nfe(sem_dtd) == chave
    assert chave_mdfe(sem_dtd) == chave


@pytest.mark.parametrize("como", [bytes, str])
def test_cstat_da_nfse_com_dtd_e_ignorado(como) -> None:
    from app.nfse.errors import extrair_cstat

    hostil = '<!DOCTYPE r [<!ENTITY x "100">]><NFSe xmlns="urn:n"><cStat>&x;</cStat></NFSe>'
    limpo = '<NFSe xmlns="urn:n"><x><cStat></cStat></x><cStat> 100 </cStat></NFSe>'
    assert extrair_cstat(como(hostil.encode()) if como is bytes else hostil) is None
    assert extrair_cstat(como(limpo.encode()) if como is bytes else limpo) == "100"


def test_extrair_cstat_ignora_xml_sem_cstat() -> None:
    from app.nfse.errors import extrair_cstat

    assert extrair_cstat(b"<NFSe/>") is None
    assert extrair_cstat("nao e xml") is None


def test_desenvelopar_abrasf_recusa_dtd_tambem_na_releitura() -> None:
    """Provedor legado com codificação declarada errada cai na releitura: ali o DTD também é recusado."""
    from app.nfse.drivers_abrasf import ErroAbrasf, desenvelopar

    # Sem declaração (UTF-8 presumido) mas em Latin-1: o comentário do prólogo traz 0xE7 **antes** do DTD,
    # então a 1ª leitura falha de sintaxe sem ver o DOCTYPE; a 2ª decodifica em ISO-8859-1 e o encontra.
    dados = (
        '<!-- ação --><!DOCTYPE r [<!ENTITY x "1">]><soap:Envelope '
        'xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><r>ação</r>'
        "</soap:Body></soap:Envelope>"
    ).encode("latin-1")
    with pytest.raises(ErroAbrasf, match="DOCTYPE"):
        desenvelopar(dados, encoding="latin-1")


@pytest.mark.parametrize("codificacao", ["utf-8"])
def test_xml_assinado_offline_com_dtd_e_recusado(codificacao) -> None:
    """NFC-e offline (cancelamento e regularização): o XML chega como texto e é recusado com DTD."""
    from app.nfe.cancelamento_nfce_offline import CancelamentoNfceInvalido, _cnpj_do_xml_assinado
    from app.nfe.regularizacao_offline import RegularizacaoInvalida, _validar_xml_offline

    texto = '<!DOCTYPE NFe [<!ENTITY x "1">]><NFe xmlns="http://www.portalfiscal.inf.br/nfe"/>'
    with pytest.raises(CancelamentoNfceInvalido, match="inválido"):
        _cnpj_do_xml_assinado(texto, "1" * 44)
    with pytest.raises(RegularizacaoInvalida, match="legível"):
        _validar_xml_offline(texto, "1" * 44)


@pytest.mark.parametrize("codificacao", CODIFICACOES)
def test_biblioteca_notasbr_recusa_dtd_em_qualquer_codificacao(codificacao) -> None:
    from notasbr.erros import XmlInvalido
    from notasbr.xml_util import parse_seguro

    for modelo in MODELOS.values():
        with pytest.raises(XmlInvalido, match="DTD"):
            parse_seguro(_codificar(modelo, codificacao))
    sem_dtd = _codificar('<?xml version="1.0" encoding="{cod}"?><r>1</r>', codificacao)
    assert parse_seguro(sem_dtd).text == "1"


def test_biblioteca_notasbr_nao_le_multibyte_nem_com_dtd() -> None:
    """Shift_JIS a stdlib não lê: o DTD não passa por esse buraco, e a recusa é o `XmlInvalido` do contrato.

    Antes saía o `ValueError` cru do `ElementTree`, que a rota de representações não traduzia (500); o fuzz de
    `test_propriedade_xml_hostil.py` achou o mesmo buraco com `utf-16-le` sem BOM.
    """
    from notasbr.erros import XmlInvalido
    from notasbr.xml_util import parse_seguro

    dados = _HOSTIL.format(cod="Shift_JIS").encode("shift_jis")
    with pytest.raises(XmlInvalido, match="multi-byte"):
        parse_seguro(dados)


def test_teto_de_tamanho_e_o_da_biblioteca_e_vem_antes_de_ler() -> None:
    from notasbr.xml_util import LIMITE_PADRAO_BYTES

    assert xml_seguro.LIMITE_XML_EXTERNO_BYTES == LIMITE_PADRAO_BYTES == 20 * 1024 * 1024
    # O libxml2 recente recusa nó de texto acima de 10.000.000 bytes sem `huge_tree` (que o parser endurecido do
    # ADR 0013 não liga). Por isso o documento no teto vem em muitos elementos curtos, não em um texto único.
    bloco = b"<i>" + b"a" * 1000 + b"</i>"
    abre, fecha = b"<r>", b"</r>"
    corpo_bytes = xml_seguro.LIMITE_XML_EXTERNO_BYTES - len(abre) - len(fecha)
    cheios, resto = divmod(corpo_bytes, len(bloco))
    # O resto (< len(bloco)) completa como texto da raiz, depois dos filhos: longe de 10 MB.
    no_teto = abre + bloco * cheios + b"b" * resto + fecha
    assert len(no_teto) == xml_seguro.LIMITE_XML_EXTERNO_BYTES
    assert xml_seguro.ler_xml_externo(no_teto).tag == "r"
    with pytest.raises(xml_seguro.XmlGrandeDemais, match="excede o teto") as erro:
        xml_seguro.ler_xml_externo(no_teto + b" ")
    assert isinstance(erro.value, etree.XMLSyntaxError)


def test_teto_sai_com_o_erro_do_dominio_de_cada_porta() -> None:
    """`XmlGrandeDemais` é `XMLSyntaxError`: cada porta o traduz como já traduzia XML inválido."""
    from app.nfe.recibo import interpretar_retorno
    from app.nfe.validacao import ErroValidacaoNFe
    from app.nfse.transport import _parece_html

    grande = b"<html>" + b" " * xml_seguro.LIMITE_XML_EXTERNO_BYTES + b"</html>"
    with pytest.raises(ErroValidacaoNFe, match="excede o teto"):
        interpretar_retorno(grande)
    # O corpo HTTP inteiro chegava aqui sem teto. A raiz é `html`, mas fora da amostra de 512 caracteres: sem o
    # teto o corpo seria lido e reconhecido; com o teto ele nem é lido.
    corpo = "<!--" + " " * xml_seguro.LIMITE_XML_EXTERNO_BYTES + "--><html/>"
    assert _parece_html(corpo) is False
    assert _parece_html("<!-- curto --><html/>") is True
