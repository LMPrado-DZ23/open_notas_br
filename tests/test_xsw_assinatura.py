"""XML Signature Wrapping (XSW): a assinatura tem de provar **este** elemento, não um sósia.

O ataque clássico: o documento traz duas cópias do nó assinado. A `Signature` continua apontando para a
cópia legítima (que o atacante escondeu em outro lugar), enquanto o elemento que o sistema **lê** é o
forjado, sem assinatura válida. Verificar só "a assinatura confere" não pega isso — é preciso amarrar o
`Reference URI` ao elemento que o negócio vai consumir.

`app/nfse/signer.exigir_documento_integro` faz três checagens antes de validar a criptografia:

1. o `Id` referenciado pela assinatura existe **exatamente uma vez** no documento;
2. o elemento com esse `Id` é o único do tipo esperado (ex.: `infDPS`) e está na posição esperada;
3. a assinatura confere criptograficamente.

Sem (1) e (2), um documento com dois `infDPS` passa na verificação e o consumidor lê o errado.
"""

from __future__ import annotations

import pytest
from app.certificates.cofre import CertificadoA1
from app.nfse import signer
from app.nfse.signer import ErroAssinatura, exigir_documento_integro
from lxml import etree

from tests.test_fase2_certificado import SENHA, gerar_pfx

NS = "{http://www.portalfiscal.inf.br/nfse}"
DS = "{http://www.w3.org/2000/09/xmldsig#}"


@pytest.fixture
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _dps(valor: str) -> bytes:
    return (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<DPS xmlns="http://www.portalfiscal.inf.br/nfse">'
        b'<infDPS Id="DPS3550308220261202123456000000000000000000000000001">'
        b"<prest><CNPJ>11222333000181</CNPJ></prest>"
        + f"<serv><xDescServ>{valor}</xDescServ></serv>".encode()
        + b"</infDPS></DPS>"
    )


def _assinado(certificado: CertificadoA1, valor: str = "servico legitimo") -> bytes:
    return signer.assinar_bytes(_dps(valor), certificado)


class TestDocumentoIntegro:
    def test_documento_legitimo_passa(self, certificado: CertificadoA1) -> None:
        xml = _assinado(certificado)
        exigir_documento_integro(xml, certificado, alvo="infDPS")  # não levanta

    def test_adulteracao_simples_recusa(self, certificado: CertificadoA1) -> None:
        """ASCII de propósito: acento composto/ decomposição mudaria os bytes e o teste passaria à toa."""
        xml = _assinado(certificado, "servico legitimo")
        adulterado = xml.replace(b"servico legitimo", b"servico adulterado")
        assert adulterado != xml, "a substituição não aconteceu: o teste não provaria nada"
        with pytest.raises(ErroAssinatura):
            exigir_documento_integro(adulterado, certificado, alvo="infDPS")

    def test_xsw_com_dois_alvos_recusa(self, certificado: CertificadoA1) -> None:
        """Ataque real: o assinado vai para um envelope e o forjado ocupa o lugar esperado."""
        legitimo = _assinado(certificado, "servico legitimo")
        raiz = etree.fromstring(legitimo)
        inf_legitimo = raiz.find(f"{NS}infDPS")
        assert inf_legitimo is not None

        forjado = etree.fromstring(
            _dps("servico forjado").replace(
                b' Id="DPS3550308220261202123456000000000000000000000000001"', b""
            )
        ).find(f"{NS}infDPS")
        assert forjado is not None

        # Move o nó legítimo (o que a assinatura cobre) para dentro de um envelope e põe o forjado no lugar.
        envelope = etree.SubElement(raiz, f"{NS}envelope")
        raiz.remove(inf_legitimo)
        envelope.append(inf_legitimo)
        raiz.append(forjado)

        ataque = etree.tostring(raiz, xml_declaration=True, encoding="UTF-8")
        with pytest.raises(ErroAssinatura):
            exigir_documento_integro(ataque, certificado, alvo="infDPS")

    def test_xsw_com_id_repetido_recusa(self, certificado: CertificadoA1) -> None:
        """Duas cópias com o mesmo `Id`: a assinatura cobre uma, o consumidor pode ler a outra."""
        legitimo = _assinado(certificado)
        raiz = etree.fromstring(legitimo)
        inf = raiz.find(f"{NS}infDPS")
        assert inf is not None
        copia = etree.fromstring(etree.tostring(inf))
        raiz.append(copia)

        ataque = etree.tostring(raiz, xml_declaration=True, encoding="UTF-8")
        with pytest.raises(ErroAssinatura):
            exigir_documento_integro(ataque, certificado, alvo="infDPS")

    def test_xml_malformado_recusa(self, certificado: CertificadoA1) -> None:
        """Entrada quebrada não pode virar exceção crua do lxml no caminho de validação."""
        with pytest.raises(ErroAssinatura, match="mal formado"):
            exigir_documento_integro(b"<DPS><infDPS", certificado, alvo="infDPS")

    def test_assinatura_sem_reference_recusa(self, certificado: CertificadoA1) -> None:
        """Sem `Reference` não há como saber o que foi assinado: recusar, não adivinhar."""
        raiz = etree.fromstring(_assinado(certificado))
        assinatura = raiz.find(f".//{DS}Signature")
        assert assinatura is not None
        referencia = assinatura.find(f"{DS}SignedInfo/{DS}Reference")
        assert referencia is not None
        referencia.getparent().remove(referencia)

        with pytest.raises(ErroAssinatura, match="sem Reference"):
            exigir_documento_integro(
                etree.tostring(raiz, xml_declaration=True, encoding="UTF-8"),
                certificado,
                alvo="infDPS",
            )

    def test_reference_uri_fora_do_documento_recusa(self, certificado: CertificadoA1) -> None:
        """URI que não é `#id` (externa ou vazia) não pode ser aceita: apontaria para outro lugar."""
        raiz = etree.fromstring(_assinado(certificado))
        referencia = raiz.find(f".//{DS}Reference")
        assert referencia is not None
        referencia.set("URI", "https://exemplo.invalido/doc.xml")

        with pytest.raises(ErroAssinatura, match="Reference URI"):
            exigir_documento_integro(
                etree.tostring(raiz, xml_declaration=True, encoding="UTF-8"),
                certificado,
                alvo="infDPS",
            )

    def test_alvo_ausente_recusa(self, certificado: CertificadoA1) -> None:
        xml = _assinado(certificado)
        with pytest.raises(ErroAssinatura):
            exigir_documento_integro(xml, certificado, alvo="infNFe")

    def test_xml_sem_assinatura_recusa(self, certificado: CertificadoA1) -> None:
        with pytest.raises(ErroAssinatura):
            exigir_documento_integro(_dps("sem assinatura"), certificado, alvo="infDPS")

    def test_assinatura_de_outro_certificado_recusa(self, certificado: CertificadoA1) -> None:
        outro = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
        xml = _assinado(outro)
        with pytest.raises(ErroAssinatura):
            exigir_documento_integro(xml, certificado, alvo="infDPS")


def test_so_o_certificado_folha_vai_no_keyinfo(certificado: CertificadoA1) -> None:
    """E0714 na Produção Restrita: o A1 ICP-Brasil traz a cadeia, e a SEFIN recusa mais de um X509Certificate."""
    assert len(certificado.material_para_assinatura()[1]) > 1, "o A1 de teste precisa ter cadeia"
    raiz = etree.fromstring(_assinado(certificado))
    assert len(raiz.findall(f".//{DS}X509Certificate")) == 1


def test_verificar_sem_certificado_e_erro_e_nao_falso(certificado: CertificadoA1) -> None:
    """Sem o certificado esperado não há o que confirmar: nem "confere" nem "não confere"."""
    with pytest.raises(ErroAssinatura, match="exige o certificado"):
        signer.verificar(_assinado(certificado), None)


def test_verificar_diz_verdadeiro_so_para_o_documento_intacto(certificado: CertificadoA1) -> None:
    xml = _assinado(certificado)
    assert signer.verificar(xml, certificado) is True
    assert signer.verificar(xml.replace(b"legitimo", b"forjado!"), certificado) is False
