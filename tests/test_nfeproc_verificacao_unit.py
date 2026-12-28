import base64

import app.nfe.nfeproc_verificacao as modulo
import pytest
from app.nfe.nfeproc_verificacao import NfeProcInvalido, verificar_nfeproc
from lxml import etree

from notasbr import xmldsig

NS_NFE = modulo.NS_NFE
NS_DSIG = modulo.NS_DSIG
CHAVE = "1" * 44


class _SchemaAceito:
    def assertValid(self, raiz):
        return None


def _assina(
    *,
    canonical=xmldsig.C14N,
    signature_method=xmldsig.RSA_SHA1,
    digest_method=xmldsig.SHA1,
    transforms=None,
    certificado="Y2VydA==",
):
    assinatura = etree.Element(f"{{{NS_DSIG}}}Signature")
    signed_info = etree.SubElement(assinatura, f"{{{NS_DSIG}}}SignedInfo")
    etree.SubElement(
        signed_info,
        f"{{{NS_DSIG}}}CanonicalizationMethod",
        Algorithm=canonical,
    )
    etree.SubElement(
        signed_info,
        f"{{{NS_DSIG}}}SignatureMethod",
        Algorithm=signature_method,
    )
    referencia = etree.SubElement(
        signed_info,
        f"{{{NS_DSIG}}}Reference",
        URI=f"#NFe{CHAVE}",
    )
    transforms_element = etree.SubElement(referencia, f"{{{NS_DSIG}}}Transforms")
    for algoritmo in transforms if transforms is not None else [xmldsig.ENVELOPED, xmldsig.C14N]:
        etree.SubElement(transforms_element, f"{{{NS_DSIG}}}Transform", Algorithm=algoritmo)
    etree.SubElement(
        referencia,
        f"{{{NS_DSIG}}}DigestMethod",
        Algorithm=digest_method,
    )
    etree.SubElement(referencia, f"{{{NS_DSIG}}}DigestValue").text = "digest"
    key_info = etree.SubElement(assinatura, f"{{{NS_DSIG}}}KeyInfo")
    x509_data = etree.SubElement(key_info, f"{{{NS_DSIG}}}X509Data")
    etree.SubElement(x509_data, f"{{{NS_DSIG}}}X509Certificate").text = certificado
    return assinatura


def _proc(*, assinatura=True, protocolo=True):
    raiz = etree.Element(f"{{{NS_NFE}}}nfeProc", versao="4.00")
    nfe = etree.SubElement(raiz, f"{{{NS_NFE}}}NFe")
    inf = etree.SubElement(nfe, f"{{{NS_NFE}}}infNFe", Id=f"NFe{CHAVE}")
    ide = etree.SubElement(inf, f"{{{NS_NFE}}}ide")
    etree.SubElement(ide, f"{{{NS_NFE}}}tpAmb").text = "2"
    if assinatura:
        nfe.append(_assina())
    if protocolo:
        prot = etree.SubElement(raiz, f"{{{NS_NFE}}}protNFe")
        inf_prot = etree.SubElement(prot, f"{{{NS_NFE}}}infProt")
        etree.SubElement(inf_prot, f"{{{NS_NFE}}}tpAmb").text = "2"
        etree.SubElement(inf_prot, f"{{{NS_NFE}}}chNFe").text = CHAVE
        etree.SubElement(inf_prot, f"{{{NS_NFE}}}digVal").text = "digest"
        etree.SubElement(inf_prot, f"{{{NS_NFE}}}nProt").text = "135260000000001"
        etree.SubElement(inf_prot, f"{{{NS_NFE}}}cStat").text = "100"
    return raiz


def _bypass_xsd(monkeypatch):
    monkeypatch.setitem(
        verificar_nfeproc.__globals__, "_schema_proc", lambda caminho: _SchemaAceito()
    )


def test_schema_proc_recusa_ausente_e_invalido(tmp_path):
    modulo._schema_proc.cache_clear()
    with pytest.raises(NfeProcInvalido, match="não encontrado"):
        modulo._schema_proc(str(tmp_path / "ausente.xsd"))

    invalido = tmp_path / "invalido.xsd"
    invalido.write_text("<schema", encoding="utf-8")
    with pytest.raises(NfeProcInvalido, match="inválido"):
        modulo._schema_proc(str(invalido))
    modulo._schema_proc.cache_clear()


def test_filho_unico_recusa_quantidade_incorreta():
    with pytest.raises(NfeProcInvalido, match="exatamente um"):
        modulo._filho_unico(etree.Element("raiz"), "filho", "filho")


@pytest.mark.parametrize(
    ("kwargs", "motivo"),
    [
        ({"canonical": "errado"}, "C14N"),
        ({"signature_method": "errado"}, "RSA-SHA1"),
        ({"digest_method": "errado"}, "SHA-1"),
        ({"transforms": [xmldsig.ENVELOPED]}, "Transforms"),
    ],
)
def test_algoritmos_restringe_allowlist(kwargs, motivo):
    with pytest.raises(NfeProcInvalido, match=motivo):
        modulo._algoritmos(_assina(**kwargs))


def test_certificado_embutido_exige_um_certificado():
    assinatura = etree.Element(f"{{{NS_DSIG}}}Signature")
    with pytest.raises(NfeProcInvalido, match="exatamente um"):
        modulo._certificado_embutido(assinatura)

    assinatura = _assina(certificado="!!!")
    with pytest.raises(NfeProcInvalido, match="inválido"):
        modulo._certificado_embutido(assinatura)


def test_verificador_cobre_tamanho_e_excecoes_do_parser(monkeypatch):
    monkeypatch.setattr(modulo, "MAX_XML_BYTES", 2)
    with pytest.raises(NfeProcInvalido, match="tamanho"):
        verificar_nfeproc(b"abc", chave_esperada=CHAVE, tp_amb_esperado="2")

    monkeypatch.setattr(modulo, "MAX_XML_BYTES", 10_000)

    def parser_invalido(*args, **kwargs):
        raise NfeProcInvalido("parser", "falha conhecida")

    monkeypatch.setattr(modulo, "_parse_xml", parser_invalido)
    with pytest.raises(NfeProcInvalido, match="falha conhecida"):
        verificar_nfeproc(b"<xml/>", chave_esperada=CHAVE, tp_amb_esperado="2")

    def parser_quebrado(*args, **kwargs):
        raise RuntimeError("falha inesperada")

    monkeypatch.setattr(modulo, "_parse_xml", parser_quebrado)
    with pytest.raises(NfeProcInvalido, match="xml_malformado"):
        verificar_nfeproc(b"<xml/>", chave_esperada=CHAVE, tp_amb_esperado="2")


def test_verificador_recusa_schema_invalido(monkeypatch):
    class SchemaQuebrado:
        def assertValid(self, raiz):
            raise etree.DocumentInvalid("schema inválido")

    monkeypatch.setitem(
        verificar_nfeproc.__globals__, "_schema_proc", lambda caminho: SchemaQuebrado()
    )
    with pytest.raises(NfeProcInvalido, match="xsd"):
        verificar_nfeproc(etree.tostring(_proc()), chave_esperada=CHAVE, tp_amb_esperado="2")

    class SchemaAusente:
        def assertValid(self, raiz):
            raise NfeProcInvalido("xsd", "schema ausente")

    monkeypatch.setitem(
        verificar_nfeproc.__globals__, "_schema_proc", lambda caminho: SchemaAusente()
    )
    with pytest.raises(NfeProcInvalido, match="schema ausente"):
        verificar_nfeproc(etree.tostring(_proc()), chave_esperada=CHAVE, tp_amb_esperado="2")


@pytest.mark.parametrize(
    ("mutador", "motivo"),
    [
        (lambda raiz: setattr(raiz, "tag", "raiz_errada"), "estrutura"),
        (
            lambda raiz: raiz.find(f".//{{{NS_NFE}}}NFe/{{{NS_NFE}}}infNFe").set("Id", "ruim"),
            "estrutura",
        ),
        (
            lambda raiz: raiz.find(f".//{{{NS_NFE}}}NFe").remove(
                raiz.find(f".//{{{NS_DSIG}}}Signature")
            ),
            "assinatura",
        ),
        (
            lambda raiz: raiz.find(f".//{{{NS_NFE}}}infNFe").set("Id", f"NFe{'2' * 44}"),
            "chave_divergente",
        ),
        (lambda raiz: etree.SubElement(raiz, "duplicado", Id=f"NFe{CHAVE}"), "estrutura"),
        (
            lambda raiz: raiz.find(f".//{{{NS_DSIG}}}Reference").set("URI", "#NFe" + "2" * 44),
            "estrutura",
        ),
        (
            lambda raiz: etree.SubElement(
                raiz.find(f".//{{{NS_DSIG}}}Signature"), f"{{{NS_DSIG}}}Object"
            ),
            "estrutura",
        ),
        (
            lambda raiz: raiz.find(f".//{{{NS_NFE}}}ide/{{{NS_NFE}}}tpAmb").__setattr__(
                "text", "1"
            ),
            "ambiente_divergente",
        ),
        (
            lambda raiz: raiz.find(f".//{{{NS_NFE}}}infProt/{{{NS_NFE}}}tpAmb").__setattr__(
                "text", "1"
            ),
            "ambiente_divergente",
        ),
        (
            lambda raiz: raiz.find(f".//{{{NS_NFE}}}infProt/{{{NS_NFE}}}digVal").__setattr__(
                "text", "outro"
            ),
            "digval_divergente",
        ),
        (
            lambda raiz: raiz.find(f".//{{{NS_NFE}}}infProt").remove(
                raiz.find(f".//{{{NS_NFE}}}infProt/{{{NS_NFE}}}digVal")
            ),
            "digval_divergente",
        ),
    ],
)
def test_verificador_recusa_estruturas_invalidas(monkeypatch, mutador, motivo):
    _bypass_xsd(monkeypatch)
    raiz = _proc()
    mutador(raiz)
    with pytest.raises(NfeProcInvalido, match=motivo):
        verificar_nfeproc(etree.tostring(raiz), chave_esperada=CHAVE, tp_amb_esperado="2")


def test_verificador_recusa_assinatura_criptografica(monkeypatch):
    _bypass_xsd(monkeypatch)

    def falha(*args, **kwargs):
        raise RuntimeError("assinatura adulterada")

    monkeypatch.setattr(modulo.XMLVerifier, "verify", falha)
    with pytest.raises(NfeProcInvalido, match="XMLDSig NF-e inválida"):
        verificar_nfeproc(etree.tostring(_proc()), chave_esperada=CHAVE, tp_amb_esperado="2")


def test_certificado_embutido_normaliza_der():
    certificado = base64.b64encode(b"certificado").decode()
    resultado = modulo._certificado_embutido(_assina(certificado=certificado))
    assert resultado.startswith("-----BEGIN CERTIFICATE-----")
