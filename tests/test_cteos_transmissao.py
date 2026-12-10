"""Transmissão do CT-e OS (`CTeRecepcaoOSV4`) contra transporte falso: nenhuma chamada de rede.

Prova o contrato do pedido que o MOC 4.00 define (envelope SOAP 1.2, `cteDadosMsg`, GZip + Base64) e a
tradução de falhas: Fault é definitivo, queda e corpo sem `Body` são transitórios.
"""

from __future__ import annotations

import base64
import gzip

import pytest
from app.core import recepcao_compactada
from app.cteos import transmissao as tx
from app.cteos.autorizacao import interpretar_retorno
from app.nfe.soap import NS_SOAP12
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte
from lxml import etree

from tests.cteos_comum import ret_cteos

URL = "https://autorizador.invalido/ws/CTeRecepcaoOSV4"
ASSINADO = (
    b'<CTeOS xmlns="http://www.portalfiscal.inf.br/cte"><infCte/>'
    b'<Signature xmlns="http://www.w3.org/2000/09/xmldsig#"/></CTeOS>'
)


class TransporteFalso:
    def __init__(self, resposta: bytes = b"", erro: Exception | None = None) -> None:
        self.resposta = resposta
        self.erro = erro
        self.chamadas: list[dict[str, object]] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.chamadas.append({"url": url, "corpo": corpo, "timeout_s": timeout_s})
        if self.erro is not None:
            raise self.erro
        return self.resposta


class TestParametrosDoMOC:
    def test_servico_e_metodo(self) -> None:
        assert tx.NS_SERVICO.endswith("/cte/wsdl/CTeRecepcaoOSV4")
        assert f"{tx.NS_SERVICO}/cteRecepcaoOS" == tx.ACAO
        assert tx.ELEMENTO_DADOS == "cteDadosMsg"
        assert tx.SOAP_VERSAO == "1.2"

    def test_compactacao_gzip_base64_e_reversivel(self) -> None:
        assert (
            gzip.decompress(base64.b64decode(recepcao_compactada.compactar(ASSINADO))) == ASSINADO
        )

    def test_compactacao_e_reprodutivel(self) -> None:
        assert recepcao_compactada.compactar(ASSINADO) == recepcao_compactada.compactar(ASSINADO)


class TestEnvio:
    async def test_envia_envelope_compactado_e_le_o_retorno(self) -> None:
        transporte = TransporteFalso(ret_cteos())
        resposta = await tx.enviar(transporte, url=URL, cteos_assinado=ASSINADO, timeout_s=5)

        assert len(transporte.chamadas) == 1
        chamada = transporte.chamadas[0]
        assert chamada["url"] == URL
        assert chamada["timeout_s"] == 5
        envelope = etree.fromstring(chamada["corpo"])  # type: ignore[arg-type]
        assert envelope.tag == f"{{{NS_SOAP12}}}Envelope"
        dados = envelope.find(f"{{{NS_SOAP12}}}Body/{{{tx.NS_SERVICO}}}cteDadosMsg")
        assert dados is not None and dados.text is not None
        assert len(dados) == 0, "o CT-e OS vai compactado em texto, não como XML embutido"
        assert gzip.decompress(base64.b64decode(dados.text)) == ASSINADO

        assert etree.QName(resposta.elemento).localname == "retCTeOS"
        assert interpretar_retorno(resposta.elemento).cstat == "100"

    async def test_sem_assinatura_nao_vai_para_a_rede(self) -> None:
        transporte = TransporteFalso(ret_cteos())
        with pytest.raises(ValueError, match="assinado"):
            await tx.enviar(transporte, url=URL, cteos_assinado=b"<CTeOS/>")
        assert transporte.chamadas == []

    async def test_url_sem_https_recusa(self) -> None:
        transporte = TransporteFalso(ret_cteos())
        with pytest.raises(ValueError, match="https"):
            await tx.enviar(transporte, url="http://x", cteos_assinado=ASSINADO)
        assert transporte.chamadas == []

    @pytest.mark.parametrize("erro", [TimeoutError("t"), ConnectionError("c"), OSError("o")])
    async def test_queda_de_rede_e_transitoria(self, erro) -> None:
        with pytest.raises(ErroTransporte):
            await tx.enviar(TransporteFalso(erro=erro), url=URL, cteos_assinado=ASSINADO)

    async def test_fault_soap_e_definitivo(self) -> None:
        fault = (
            f'<soap:Envelope xmlns:soap="{NS_SOAP12}"><soap:Body><soap:Fault>'
            "<soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            '<soap:Reason><soap:Text xml:lang="pt">falha</soap:Text></soap:Reason>'
            "</soap:Fault></soap:Body></soap:Envelope>"
        ).encode()
        with pytest.raises(ErroSefazDefinitivo, match="SOAP Fault"):
            await tx.enviar(TransporteFalso(fault), url=URL, cteos_assinado=ASSINADO)

    async def test_resposta_sem_body_e_transitoria(self) -> None:
        with pytest.raises(ErroTransporte, match="resposta inesperada"):
            await tx.enviar(
                TransporteFalso(b"<html>gateway</html>"), url=URL, cteos_assinado=ASSINADO
            )
