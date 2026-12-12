"""Transmissão de CT-e/MDF-e: parâmetros do WSDL travados e recusa de documento não assinado."""

from __future__ import annotations

import base64
import gzip

import pytest
from app.cte import transmissao as cte_tx
from app.mdfe import transmissao as mdfe_tx
from lxml import etree


class TestParametrosCTe:
    def test_soap_e_12(self) -> None:
        assert cte_tx.SERVICO.soap_versao == "1.2"

    def test_wrapper_e_cte_dados_msg(self) -> None:
        assert cte_tx.SERVICO.elemento_dados == "cteDadosMsg"

    def test_acao_e_da_recepcao_sincrona(self) -> None:
        assert f"{cte_tx.SERVICO.ns_servico}/cteRecepcao" == cte_tx.SERVICO.acao

    def test_namespace_e_o_da_v4(self) -> None:
        assert cte_tx.SERVICO.ns_servico.endswith("CTeRecepcaoSincV4")


class TestParametrosMDFe:
    def test_soap_e_12(self) -> None:
        assert mdfe_tx.SERVICO.soap_versao == "1.2"

    def test_wrapper_e_mdfe_dados_msg(self) -> None:
        assert mdfe_tx.SERVICO.elemento_dados == "mdfeDadosMsg"

    def test_acao_e_da_recepcao(self) -> None:
        assert f"{mdfe_tx.SERVICO.ns_servico}/mdfeRecepcao" == mdfe_tx.SERVICO.acao


class TestRecusaSemAssinatura:
    async def test_cte_sem_assinatura_nao_vai_para_a_rede(self) -> None:
        with pytest.raises(ValueError, match="assinado"):
            await cte_tx.enviar(None, url="https://x", cte_assinado=b"<CTe/>")  # type: ignore[arg-type]

    async def test_mdfe_sem_assinatura_nao_vai_para_a_rede(self) -> None:
        with pytest.raises(ValueError, match="assinado"):
            await mdfe_tx.enviar(None, url="https://x", mdfe_assinado=b"<MDFe/>")  # type: ignore[arg-type]


NS_SOAP12 = "http://www.w3.org/2003/05/soap-envelope"
NS_CTE = "http://www.portalfiscal.inf.br/cte"
NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
CHAVE = "52261111222333000181570010000000011123456785"


def _resposta(ns: str, raiz: str) -> bytes:
    return (
        f'<soap12:Envelope xmlns:soap12="{NS_SOAP12}"><soap12:Body>'
        f'<{raiz} xmlns="{ns}" versao="4.00"><cStat>100</cStat></{raiz}>'
        "</soap12:Body></soap12:Envelope>"
    ).encode()


class _TransporteFalso:
    """Captura o envelope que iria para a rede, sem tocar a rede."""

    def __init__(self, *respostas: bytes) -> None:
        # Uma resposta por chamada, na ordem: o retorno é conferido contra o serviço chamado.
        self.respostas = respostas
        self.corpos: list[bytes] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.corpos.append(corpo)
        return self.respostas[len(self.corpos) - 1]


def _dados_msg(corpo: bytes, ns_servico: str, elemento: str) -> etree._Element:
    alvo = etree.fromstring(corpo).find(f"{{{NS_SOAP12}}}Body/{{{ns_servico}}}{elemento}")
    assert alvo is not None, f"{elemento} ausente ou no namespace errado"
    return alvo


def _descompactado(dados: etree._Element) -> bytes:
    assert len(dados) == 0, "a recepção leva o documento compactado em texto, não XML embutido"
    assert dados.text is not None
    return gzip.decompress(base64.b64decode(dados.text, validate=True))


class TestRecepcaoCompactada:
    """MOC CT-e 4.00 §3.4.1/§4.2 e MOC MDF-e 3.00b §3.4.1/§4.2: recepção vai em GZip + Base64."""

    async def test_cte_57_vai_compactado_e_identico_byte_a_byte(self) -> None:
        xml = b'<CTe xmlns="http://www.portalfiscal.inf.br/cte"><Signature xmlns="http://www.w3.org/2000/09/xmldsig#"/></CTe>'
        transporte = _TransporteFalso(_resposta(NS_CTE, "retCTe"))
        resposta = await cte_tx.enviar(transporte, url="https://exemplo/cte", cte_assinado=xml)
        dados = _dados_msg(transporte.corpos[0], cte_tx.SERVICO.ns_servico, "cteDadosMsg")
        assert _descompactado(dados) == xml
        assert etree.QName(resposta.elemento).localname == "retCTe"

    async def test_mdfe_vai_compactado_e_identico_byte_a_byte(self) -> None:
        xml = b'<MDFe xmlns="http://www.portalfiscal.inf.br/mdfe"><Signature xmlns="http://www.w3.org/2000/09/xmldsig#"/></MDFe>'
        transporte = _TransporteFalso(_resposta(NS_MDFE, "retMDFe"))
        resposta = await mdfe_tx.enviar(transporte, url="https://exemplo/mdfe", mdfe_assinado=xml)
        dados = _dados_msg(transporte.corpos[0], mdfe_tx.SERVICO.ns_servico, "mdfeDadosMsg")
        assert _descompactado(dados) == xml
        assert etree.QName(resposta.elemento).localname == "retMDFe"


class TestDemaisServicosSemCompactacao:
    """Consulta, status e evento continuam em XML puro (MOC CT-e §4.5-4.7; MOC MDF-e §3.4.1, §4.3-4.6)."""

    @staticmethod
    def _xml_puro(corpo: bytes, ns_servico: str, elemento: str, raiz_esperada: str) -> None:
        dados = _dados_msg(corpo, ns_servico, elemento)
        assert (dados.text or "").strip() == ""
        assert [etree.QName(filho).localname for filho in dados] == [raiz_esperada]

    async def test_cte_consulta_status_e_evento(self) -> None:
        from app.cte import consulta, consulta_situacao, evento
        from app.nfe.transporte import ClienteSefaz

        transporte = _TransporteFalso(
            _resposta(NS_CTE, "retConsStatServCTe"),
            _resposta(NS_CTE, "retConsSitCTe"),
            _resposta(NS_CTE, "retEventoCTe"),
        )
        sefaz = ClienteSefaz(transporte)
        await consulta.consultar_status(
            sefaz,
            url="https://exemplo/st",
            cuf="52",
            ambiente="2",
        )
        await consulta_situacao.consultar_situacao(
            sefaz,
            url="https://exemplo/sit",
            chave=CHAVE,
            ambiente="2",
        )
        await evento.enviar_evento(
            sefaz,
            url="https://exemplo/ev",
            evento_assinado=b'<eventoCTe xmlns="http://www.portalfiscal.inf.br/cte"><Signature xmlns="http://www.w3.org/2000/09/xmldsig#"/></eventoCTe>',
        )
        status, situacao, ev = transporte.corpos
        self._xml_puro(status, consulta.SERVICO.ns_servico, "cteDadosMsg", "consStatServCTe")
        self._xml_puro(situacao, consulta_situacao.SERVICO.ns_servico, "cteDadosMsg", "consSitCTe")
        self._xml_puro(ev, evento.SERVICO.ns_servico, "cteDadosMsg", "eventoCTe")

    async def test_mdfe_consulta_status_e_evento(self) -> None:
        from app.mdfe import consulta, consulta_situacao, evento
        from app.nfe.transporte import ClienteSefaz

        transporte = _TransporteFalso(
            _resposta(NS_MDFE, "retConsStatServMDFe"),
            _resposta(NS_MDFE, "retConsSitMDFe"),
            _resposta(NS_MDFE, "retEventoMDFe"),
        )
        sefaz = ClienteSefaz(transporte)
        await consulta.consultar_status(
            sefaz,
            url="https://exemplo/st",
            ambiente="2",
        )
        await consulta_situacao.consultar_situacao(
            sefaz,
            url="https://exemplo/sit",
            chave=CHAVE.replace("57", "58", 1),
            ambiente="2",
        )
        await evento.enviar_evento(
            sefaz,
            url="https://exemplo/ev",
            evento_assinado=b'<eventoMDFe xmlns="http://www.portalfiscal.inf.br/mdfe"><Signature xmlns="http://www.w3.org/2000/09/xmldsig#"/></eventoMDFe>',
        )
        status, situacao, ev = transporte.corpos
        self._xml_puro(status, consulta.SERVICO.ns_servico, "mdfeDadosMsg", "consStatServMDFe")
        self._xml_puro(
            situacao, consulta_situacao.SERVICO.ns_servico, "mdfeDadosMsg", "consSitMDFe"
        )
        self._xml_puro(ev, evento.SERVICO.ns_servico, "mdfeDadosMsg", "eventoMDFe")
