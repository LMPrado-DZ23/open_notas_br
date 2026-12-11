"""Configuração do envelope SOAP por serviço: action e namespace do elemento de dados.

Descoberto com chamadas reais (auditoria §28): GO aceita `action=""` e o elemento de dados no namespace
fiscal; SVRS recusa. A progressão medida foi:

    HTTP 500  -> `action` ausente
    cStat 242 -> elemento de dados no namespace errado ("Mensagem SOAP inválida")
    cStat 215 -> envelope aceito, XML fiscal recusado por schema

Os valores vêm do registro de serviços (`app.core.servicos_soap`), conferido contra o WSDL oficial e as demais
fontes em `tests/test_servicos_soap.py` — nunca de tentativa e erro às cegas.
"""

from __future__ import annotations

from dataclasses import replace

from app.core import servicos_soap
from app.core.servicos_soap import NS_NFE
from app.nfe.soap import NS_SOAP11, NS_SOAP12, desenvelopar, envelopar
from lxml import etree

STATUS = servicos_soap.NFE_STATUS
NS_SERVICO = STATUS.ns_servico
FISCAL = b'<consStatServ xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00"><tpAmb>2</tpAmb></consStatServ>'


class TestNamespaceDoElementoDeDados:
    def test_elemento_de_dados_fica_no_namespace_do_servico_nunca_no_fiscal(self) -> None:
        # Antes, sem `ns_servico`, o elemento ia para o namespace fiscal: o SVRS recusa com 242.
        raiz = etree.fromstring(envelopar(FISCAL, STATUS))
        assert raiz.find(f".//{{{NS_SERVICO}}}nfeDadosMsg") is not None
        assert raiz.find(f".//{{{NS_NFE}}}nfeDadosMsg") is None

    def test_xml_fiscal_preservado_dentro_do_envelope(self) -> None:
        raiz = etree.fromstring(envelopar(FISCAL, STATUS))
        fiscal = raiz.find(f".//{{{NS_NFE}}}consStatServ")
        assert fiscal is not None
        assert fiscal.get("versao") == "4.00"

    def test_elemento_de_dados_contem_o_fiscal_como_filho(self) -> None:
        # `desenvelopar` é para RESPOSTA. Para o envelope de ENVIO o contrato é: o Body tem o elemento de dados e o
        # fiscal é filho dele.
        raiz = etree.fromstring(envelopar(FISCAL, STATUS))
        corpo = raiz.find(f".//{{{NS_SOAP12}}}Body")
        assert corpo is not None
        elemento = corpo[0]
        assert etree.QName(elemento).localname == "nfeDadosMsg"
        assert etree.QName(elemento[0]).localname == "consStatServ"


class TestActionNoTransporte:
    def test_transporte_aceita_soap_action(self) -> None:
        from app.nfe.transporte import TransporteHTTP

        transporte = TransporteHTTP(cliente=None, soap_action=STATUS.acao)
        assert transporte._soap_action.endswith("nfeStatusServicoNF")

    def test_sem_action_o_padrao_e_vazio(self) -> None:
        from app.nfe.transporte import TransporteHTTP

        assert TransporteHTTP()._soap_action == ""


class TestSoap11:
    """Os `.asmx` publicam os dois bindings; o envelope segue a versão da entrada."""

    def test_envelope_11_usa_namespace_soap_11(self) -> None:
        envelope = envelopar(FISCAL, replace(STATUS, soap_versao="1.1"))
        assert NS_SOAP11.encode() in envelope
        assert NS_SOAP12.encode() not in envelope

    def test_envelope_12_e_o_do_registro(self) -> None:
        assert NS_SOAP12.encode() in envelopar(FISCAL, STATUS)

    def test_fiscal_usa_namespace_padrao_e_nao_prefixo(self) -> None:
        # Achado medido: se o envelope declara o prefixo `nfe`, o lxml serializa o XML fiscal
        # como `<nfe:consStatServ>` e o SVRS recusa com 215 "Falha no schema XML".
        envelope = envelopar(FISCAL, replace(STATUS, soap_versao="1.1")).decode()
        assert "<nfe:consStatServ" not in envelope
        assert "<consStatServ xmlns=" in envelope
        assert 'versao="4.00"' in envelope

    def test_desenvelopar_le_resposta_soap_11(self) -> None:
        resposta = (
            b'<?xml version="1.0"?>'
            b'<soap:Envelope xmlns:soap="' + NS_SOAP11.encode() + b'">'
            b'<soap:Body><retConsStatServ xmlns="http://www.portalfiscal.inf.br/nfe" '
            b'versao="4.00"><cStat>107</cStat></retConsStatServ></soap:Body></soap:Envelope>'
        )
        extraido = desenvelopar(resposta, STATUS)
        assert etree.QName(extraido).localname == "retConsStatServ"

    def test_desenvelopar_le_resposta_soap_12(self) -> None:
        resposta = (
            b'<?xml version="1.0"?>'
            b'<env:Envelope xmlns:env="' + NS_SOAP12.encode() + b'">'
            b'<env:Body><retConsStatServ xmlns="http://www.portalfiscal.inf.br/nfe" '
            b'versao="4.00"><cStat>107</cStat></retConsStatServ></env:Body></env:Envelope>'
        )
        extraido = desenvelopar(resposta, STATUS)
        assert etree.QName(extraido).localname == "retConsStatServ"


class TestElementoDeDadosDoServico:
    """O nome do elemento de dados e o embrulho de resposta variam por documento — medido ao vivo."""

    def test_cte_usa_cte_dados_msg(self) -> None:
        cte = servicos_soap.CTE_STATUS
        fiscal = b'<consStatServCTe xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00"/>'
        envelope = envelopar(fiscal, cte)
        assert b"cteDadosMsg" in envelope
        assert b"nfeDadosMsg" not in envelope

    def test_desenvelopar_salta_result_de_cte(self) -> None:
        # O CT-e embrulha a resposta em `cteStatusServicoCTResult`, que NAO termina em
        # `ResultMsg`. Sem este salto, `cStat` era lido como None.
        resposta = (
            b'<?xml version="1.0"?>'
            b'<soap:Envelope xmlns:soap="' + NS_SOAP12.encode() + b'">'
            b'<soap:Body><cteStatusServicoCTResult xmlns="http://www.portalfiscal.inf.br/cte/wsdl/CTeStatusServicoV4">'
            b'<retConsStatServCTe xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00">'
            b"<cStat>107</cStat></retConsStatServCTe></cteStatusServicoCTResult>"
            b"</soap:Body></soap:Envelope>"
        )
        extraido = desenvelopar(resposta, servicos_soap.CTE_STATUS)
        assert etree.QName(extraido).localname == "retConsStatServCTe"

    def test_texto_le_cstat_de_namespace_cte(self) -> None:
        from app.nfe.transporte import RespostaSefaz

        xml = (
            b'<retConsStatServCTe xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00">'
            b"<cStat>107</cStat></retConsStatServCTe>"
        )
        resposta = RespostaSefaz(xml=xml, elemento=etree.fromstring(xml))
        assert resposta.cstat == "107"
