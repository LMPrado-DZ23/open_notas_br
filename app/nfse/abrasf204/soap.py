"""Envelope SOAP do WSDL oficial ABRASF 2.04 (`nfse.wsdl`, pacote `wsdl-nfse-v2-04`).

O que o WSDL fixa, e este módulo segue:

- binding `soap:binding style="document"` com namespace `http://schemas.xmlsoap.org/wsdl/soap/`, ou
  seja **SOAP 1.1**, `soapAction` = `http://nfse.abrasf.org.br/<Operacao>`;
- cada operação recebe o elemento `ws:<Operacao>Request` (namespace `http://nfse.abrasf.org.br`) com dois
  filhos **não qualificados** (o `xsd:schema` do WSDL não declara `elementFormDefault`):
  `nfseCabecMsg` e `nfseDadosMsg`, ambos `xsd:string`;
- a resposta é `ws:<Operacao>Response` com `outputXML` (`xsd:string`).

Manual 2.04, item 9.2: os documentos XML "serão enviados de forma textual (como uma string) como
parâmetros do serviço". Por isso cabeçalho e dados entram como **texto escapado**, não como XML aninhado.

SOAP 1.2 não está no WSDL oficial. Fica aceito só como parâmetro explícito de **quem chama**
(`versao_soap` em `resolver_emissor`/`ConfiguracaoAbrasf204`), para provedor que publique binding 1.2 no
próprio WSDL; o registro `municipios_nfse` não tem coluna para isso. O padrão é 1.1.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Final

from lxml import etree

from app.nfse.abrasf204.esquema import ErroLeiauteAbrasf, ler_xml

NS_WS: Final = "http://nfse.abrasf.org.br"
NS_SOAP11: Final = "http://schemas.xmlsoap.org/soap/envelope/"
NS_SOAP12: Final = "http://www.w3.org/2003/05/soap-envelope"
VERSOES_SOAP: Final = {"1.1": NS_SOAP11, "1.2": NS_SOAP12}


class Operacao(StrEnum):
    """Operações do `portType` do WSDL implementadas por este driver."""

    GERAR_NFSE = "GerarNfse"
    RECEPCIONAR_LOTE_RPS = "RecepcionarLoteRps"
    RECEPCIONAR_LOTE_RPS_SINCRONO = "RecepcionarLoteRpsSincrono"
    CONSULTAR_NFSE_POR_RPS = "ConsultarNfsePorRps"
    CONSULTAR_LOTE_RPS = "ConsultarLoteRps"
    CANCELAR_NFSE = "CancelarNfse"
    SUBSTITUIR_NFSE = "SubstituirNfse"
    CONSULTAR_NFSE_SERVICO_PRESTADO = "ConsultarNfseServicoPrestado"
    CONSULTAR_NFSE_SERVICO_TOMADO = "ConsultarNfseServicoTomado"
    CONSULTAR_NFSE_POR_FAIXA = "ConsultarNfsePorFaixa"

    @property
    def acao_soap(self) -> str:
        """`soap:operation/@soapAction` do binding."""
        return f"{NS_WS}/{self.value}"


#: Declaração XML no início do texto de `outputXML`. O texto já foi decodificado pelo parser do envelope;
#: manter a declaração faria um `encoding="ISO-8859-1"` declarado reinterpretar bytes que agora são UTF-8.
_DECLARACAO = re.compile(r"^\s*<\?xml[^?]*\?>")


class ErroSoap(Exception):
    """Envelope de resposta inválido ou `Fault` do provedor."""


def _ns_soap(versao_soap: str) -> str:
    try:
        return VERSOES_SOAP[versao_soap]
    except KeyError as exc:
        raise ErroSoap(f"versão de SOAP não suportada: {versao_soap!r}") from exc


def envelopar(
    operacao: Operacao, *, cabecalho: bytes, dados: bytes, versao_soap: str = "1.1"
) -> bytes:
    """Monta o envelope `document/literal wrapped` da operação."""
    ns_soap = _ns_soap(versao_soap)
    envelope = etree.Element(f"{{{ns_soap}}}Envelope", nsmap={"soap": ns_soap, "ws": NS_WS})
    corpo = etree.SubElement(envelope, f"{{{ns_soap}}}Body")
    pedido = etree.SubElement(corpo, f"{{{NS_WS}}}{operacao.value}Request")
    etree.SubElement(pedido, "nfseCabecMsg").text = cabecalho.decode("utf-8")
    etree.SubElement(pedido, "nfseDadosMsg").text = dados.decode("utf-8")
    return etree.tostring(envelope, encoding="UTF-8", xml_declaration=True)


def _codigo_fault(fault: etree._Element) -> str:
    """`faultcode` (1.1) ou `Code/Value` (1.2). Só o código: o texto do Fault (`faultstring`, `Reason/Text`) pode
    repetir o pedido (tomador, credencial) e não vai à mensagem; a resposta bruta, mascarada, fica no XML guardado."""
    for caminho in ("faultcode", f"{{{NS_SOAP12}}}Code/{{{NS_SOAP12}}}Value"):
        alvo = fault.find(caminho)
        if alvo is not None and alvo.text and alvo.text.strip():
            return alvo.text.strip()
    return "sem código"


def desenvelopar(operacao: Operacao, resposta: bytes, *, versao_soap: str = "1.1") -> bytes:
    """Extrai o XML de `outputXML` da resposta da operação, como bytes UTF-8."""
    ns_soap = _ns_soap(versao_soap)
    try:
        raiz = ler_xml(resposta, contexto="envelope SOAP de resposta")
    except ErroLeiauteAbrasf as exc:
        raise ErroSoap(str(exc)) from exc
    corpo = raiz.find(f"{{{ns_soap}}}Body")
    if raiz.tag != f"{{{ns_soap}}}Envelope" or corpo is None:
        raise ErroSoap(f"resposta não é envelope SOAP {versao_soap}")
    fault = corpo.find(f"{{{ns_soap}}}Fault")
    if fault is not None:
        raise ErroSoap(f"SOAP Fault do provedor ({_codigo_fault(fault)})")
    saida = corpo.find(f"{{{NS_WS}}}{operacao.value}Response/outputXML")
    if saida is None or not (saida.text or "").strip():
        raise ErroSoap(f"resposta sem {operacao.value}Response/outputXML")
    return _DECLARACAO.sub("", saida.text).strip().encode("utf-8")
