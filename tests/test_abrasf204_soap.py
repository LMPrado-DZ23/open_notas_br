"""Envelope SOAP do WSDL oficial ABRASF 2.04."""

from __future__ import annotations

import pytest
from app.nfse.abrasf204.soap import (
    NS_SOAP11,
    NS_SOAP12,
    NS_WS,
    ErroSoap,
    Operacao,
    desenvelopar,
    envelopar,
)
from lxml import etree

from tests.apoio_abrasf204 import envelope_soap

DADOS = b'<GerarNfseEnvio xmlns="http://www.abrasf.org.br/nfse.xsd"><Rps/></GerarNfseEnvio>'
CABECALHO = b'<cabecalho versao="2.04"><versaoDados>2.04</versaoDados></cabecalho>'


class TestEnvelopar:
    def test_document_literal_wrapped_soap11(self) -> None:
        raiz = etree.fromstring(envelopar(Operacao.GERAR_NFSE, cabecalho=CABECALHO, dados=DADOS))
        assert raiz.tag == f"{{{NS_SOAP11}}}Envelope"
        pedido = raiz.find(f"{{{NS_SOAP11}}}Body/{{{NS_WS}}}GerarNfseRequest")
        # Filhos não qualificados, como no `xsd:schema` do WSDL (sem elementFormDefault).
        assert [filho.tag for filho in pedido] == ["nfseCabecMsg", "nfseDadosMsg"]
        # O XML de dados vai como texto (xsd:string), não como elemento aninhado.
        assert pedido.findtext("nfseDadosMsg").encode() == DADOS
        assert pedido.findtext("nfseCabecMsg").encode() == CABECALHO

    def test_texto_escapado_no_fio(self) -> None:
        bruto = envelopar(Operacao.GERAR_NFSE, cabecalho=CABECALHO, dados=DADOS)
        assert b"&lt;GerarNfseEnvio" in bruto
        assert bruto.startswith(b"<?xml version='1.0' encoding='UTF-8'?>")

    def test_soap12_quando_o_registro_pede(self) -> None:
        raiz = etree.fromstring(
            envelopar(Operacao.CANCELAR_NFSE, cabecalho=CABECALHO, dados=DADOS, versao_soap="1.2")
        )
        assert raiz.find(f"{{{NS_SOAP12}}}Body/{{{NS_WS}}}CancelarNfseRequest") is not None

    def test_versao_desconhecida(self) -> None:
        with pytest.raises(ErroSoap, match="não suportada"):
            envelopar(Operacao.GERAR_NFSE, cabecalho=CABECALHO, dados=DADOS, versao_soap="2.0")

    @pytest.mark.parametrize("operacao", list(Operacao))
    def test_soap_action_do_wsdl(self, operacao) -> None:
        assert operacao.acao_soap == f"http://nfse.abrasf.org.br/{operacao.value}"


class TestDesenvelopar:
    def test_extrai_output_xml(self) -> None:
        bruto = envelope_soap(Operacao.GERAR_NFSE, "<Resposta/>")
        assert desenvelopar(Operacao.GERAR_NFSE, bruto) == b"<Resposta/>"

    def test_descarta_declaracao_do_texto(self) -> None:
        bruto = envelope_soap(
            Operacao.GERAR_NFSE,
            "<Resposta>ação</Resposta>",
            declaracao='<?xml version="1.0" encoding="ISO-8859-1"?>',
        )
        assert desenvelopar(Operacao.GERAR_NFSE, bruto) == "<Resposta>ação</Resposta>".encode()

    def test_fault_soap11(self) -> None:
        bruto = (
            f'<s:Envelope xmlns:s="{NS_SOAP11}"><s:Body><s:Fault><faultcode>s:Server</faultcode>'
            "<faultstring>certificado recusado</faultstring></s:Fault></s:Body></s:Envelope>"
        ).encode()
        with pytest.raises(ErroSoap) as erro:
            desenvelopar(Operacao.GERAR_NFSE, bruto)
        # Só o código: o texto do Fault pode repetir o pedido.
        assert str(erro.value) == "SOAP Fault do provedor (s:Server)"

    def test_fault_soap12(self) -> None:
        bruto = (
            f'<s:Envelope xmlns:s="{NS_SOAP12}"><s:Body><s:Fault><s:Reason>'
            '<s:Text xml:lang="pt">servico indisponivel</s:Text></s:Reason></s:Fault></s:Body></s:Envelope>'
        ).encode()
        with pytest.raises(ErroSoap) as erro:
            desenvelopar(Operacao.GERAR_NFSE, bruto, versao_soap="1.2")
        assert str(erro.value) == "SOAP Fault do provedor (sem código)"
        com_codigo = bruto.replace(
            b"<s:Reason>", b"<s:Code><s:Value>s:Receiver</s:Value></s:Code><s:Reason>"
        )
        with pytest.raises(ErroSoap, match=r"^SOAP Fault do provedor \(s:Receiver\)$"):
            desenvelopar(Operacao.GERAR_NFSE, com_codigo, versao_soap="1.2")

    def test_fault_sem_descricao(self) -> None:
        bruto = (
            f'<s:Envelope xmlns:s="{NS_SOAP11}"><s:Body><s:Fault/></s:Body></s:Envelope>'.encode()
        )
        with pytest.raises(ErroSoap, match=r"\(sem código\)"):
            desenvelopar(Operacao.GERAR_NFSE, bruto)

    @pytest.mark.parametrize(
        "bruto",
        [
            b"<nao-e-soap/>",
            f'<s:Envelope xmlns:s="{NS_SOAP11}"/>'.encode(),
            f'<s:Body xmlns:s="{NS_SOAP11}"><s:Body/></s:Body>'.encode(),
        ],
        ids=["sem_envelope", "sem_body", "raiz_errada"],
    )
    def test_nao_e_envelope(self, bruto) -> None:
        with pytest.raises(ErroSoap, match="não é envelope"):
            desenvelopar(Operacao.GERAR_NFSE, bruto)

    def test_resposta_de_outra_operacao(self) -> None:
        bruto = envelope_soap(Operacao.CANCELAR_NFSE, "<Resposta/>")
        with pytest.raises(ErroSoap, match="GerarNfseResponse/outputXML"):
            desenvelopar(Operacao.GERAR_NFSE, bruto)

    def test_output_vazio(self) -> None:
        bruto = envelope_soap(Operacao.GERAR_NFSE, "   ")
        with pytest.raises(ErroSoap, match="outputXML"):
            desenvelopar(Operacao.GERAR_NFSE, bruto)

    def test_malformado(self) -> None:
        with pytest.raises(ErroSoap, match="malformado"):
            desenvelopar(Operacao.GERAR_NFSE, b"<s:Envelope")
