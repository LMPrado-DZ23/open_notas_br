"""Conferência do envelope SOAP que chegou ao autorizador, contra a entrada do registro de serviços.

Fica fora dos módulos de teste porque o teste de rota (servidor mTLS local, `tests/test_transporte_mtls.py`) e o
teste unitário do `envelopar` (`tests/test_servicos_soap.py`) usam a mesma régua — importar de `test_x` em `test_y`
cria dependência entre testes.

O esperado **não** é escrito à mão aqui: vem da entrada do registro, que por sua vez é conferida contra a fonte
(WSDL versionado, catálogo do ACBr, XSD) em `tests/test_servicos_soap.py`.
"""

from __future__ import annotations

import base64
import gzip

from app.core.servicos_soap import ServicoSoap
from lxml import etree

NS_SOAP12 = "http://www.w3.org/2003/05/soap-envelope"
NS_SOAP11 = "http://schemas.xmlsoap.org/soap/envelope/"
_NS_FISCAIS = {
    "http://www.portalfiscal.inf.br/nfe",
    "http://www.portalfiscal.inf.br/cte",
    "http://www.portalfiscal.inf.br/mdfe",
    "http://www.portalfiscal.inf.br/nfcom",
    "http://www.portalfiscal.inf.br/nfag",
    "http://www.portalfiscal.inf.br/nfgas",
    "http://www.portalfiscal.inf.br/nf3e",
    "http://www.portalfiscal.inf.br/bpe",
    "http://www.portalfiscal.inf.br/dce",
}


def conferir_envelope(corpo: bytes, servico: ServicoSoap) -> etree._Element:
    """Confere versão SOAP, ausência de Header, namespace e elemento de dados; devolve a raiz fiscal enviada."""
    raiz = etree.fromstring(corpo)
    ns_soap = NS_SOAP12 if servico.soap_versao == "1.2" else NS_SOAP11
    assert raiz.tag == f"{{{ns_soap}}}Envelope", raiz.tag
    assert raiz.find(f"{{{ns_soap}}}Header") is None, "nenhum serviço do registro leva SOAP Header"
    corpo_soap = raiz.find(f"{{{ns_soap}}}Body")
    assert corpo_soap is not None and len(corpo_soap) == 1
    alvo = corpo_soap[0]
    if servico.elemento_operacao:
        assert alvo.tag == f"{{{servico.ns_servico}}}{servico.elemento_operacao}", alvo.tag
        assert len(alvo) == 1
        alvo = alvo[0]
    assert alvo.tag == f"{{{servico.ns_servico}}}{servico.elemento_dados}", alvo.tag
    if servico.compactado:
        assert len(alvo) == 0, "área de dados compactada vai como texto"
        fiscal = etree.fromstring(gzip.decompress(base64.b64decode(alvo.text or "")))
    else:
        assert len(alvo) == 1, "o elemento de dados carrega exatamente o documento fiscal"
        fiscal = alvo[0]
    assert etree.QName(fiscal).namespace in _NS_FISCAIS, fiscal.tag
    return fiscal


__all__ = ["NS_SOAP11", "NS_SOAP12", "conferir_envelope"]
