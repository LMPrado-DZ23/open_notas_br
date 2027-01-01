"""Transporte HTTP: contrato do pedido e tradução de status."""

from __future__ import annotations

import httpx
import pytest
from app.core import servicos_soap
from app.core.circuit import FalhaDaEmpresa
from app.nfe.transporte import ClienteSefaz, ErroTransporte, TransporteHTTP

URL = "https://homologacao.sefaz.example/nfe/status"

RESPOSTA_OK = (
    b'<soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope">'
    b'<soap12:Body><retConsStatServ xmlns="http://www.portalfiscal.inf.br/nfe">'
    b"<cStat>107</cStat></retConsStatServ></soap12:Body></soap12:Envelope>"
)


def transporte_contra(handler) -> TransporteHTTP:
    """Transporte real, com `httpx` falando com um handler ASGI local (sem rede)."""
    return TransporteHTTP(cliente=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


class TestContratoDoPedido:
    async def test_envia_como_soap_xml_e_nao_text_xml(self) -> None:
        # SOAP 1.2 usa application/soap+xml; text/xml é SOAP 1.1.
        visto: dict[str, str] = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            visto["content_type"] = request.headers.get("content-type", "")
            visto["accept"] = request.headers.get("accept", "")
            return httpx.Response(200, content=RESPOSTA_OK)

        await transporte_contra(handler).enviar(url=URL, corpo=b"<x/>", timeout_s=10)
        assert visto["content_type"].startswith("application/soap+xml")
        assert visto["accept"] == "application/soap+xml"

    async def test_corpo_chega_intacto(self) -> None:
        recebido: list[bytes] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            recebido.append(request.content)
            return httpx.Response(200, content=RESPOSTA_OK)

        corpo = b"<soap12:Envelope/>"
        await transporte_contra(handler).enviar(url=URL, corpo=corpo, timeout_s=10)
        assert recebido == [corpo]

    async def test_devolve_o_conteudo_bruto(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=RESPOSTA_OK)

        saida = await transporte_contra(handler).enviar(url=URL, corpo=b"<x/>", timeout_s=10)
        assert saida == RESPOSTA_OK


class TestStatus:
    async def test_500_e_transitorio(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, content=b"indisponivel")

        with pytest.raises(ErroTransporte, match="503"):
            await transporte_contra(handler).enviar(url=URL, corpo=b"<x/>", timeout_s=10)

    @pytest.mark.parametrize("status", [500, 502, 503, 504])
    async def test_5xx_sempre_transitorio(self, status: int) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, content=b"erro")

        with pytest.raises(ErroTransporte):
            await transporte_contra(handler).enviar(url=URL, corpo=b"<x/>", timeout_s=10)


class TestMutualTLS:
    async def test_ssl_context_vai_para_verify(
        self, monkeypatch, cliente_real_com_rede_trocada
    ) -> None:
        """Com contexto mTLS pronto, o `httpx` recebe `verify=<contexto>`, não PEM por caminho.

        Regressão real (auditoria §41): a rota de status lia `certificado.cert_pem`, atributo
        que o cofre **não** expõe (é `_cert_pem`, privado de propósito), e estourava
        `AttributeError` — 500 em toda chamada com certificado presente.
        """
        visto: dict[str, object] = {}

        class FakeClient:
            def __init__(self, **kwargs) -> None:
                visto.update(kwargs)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc) -> bool:
                return False

            async def post(self, url, content=None, headers=None) -> httpx.Response:
                return httpx.Response(200, content=RESPOSTA_OK)

        monkeypatch.setattr(httpx, "AsyncClient", FakeClient)

        contexto = object()
        transporte = TransporteHTTP(ssl_context=contexto, soap_action="acao", soap_versao="1.2")
        await transporte.enviar(url=URL, corpo=b"<x/>", timeout_s=10)

        assert visto["verify"] is contexto
        assert visto["cert"] is None


class TestIntegracaoComCliente:
    async def test_cliente_usa_o_transporte_http(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=RESPOSTA_OK)

        cliente = ClienteSefaz(transporte_contra(handler))
        resposta = await cliente.chamar(
            url=URL, xml_fiscal=b"<consStatServ/>", servico=servicos_soap.NFE_STATUS
        )
        assert resposta.cstat == "107"


def _fault(codigo: bytes, ns: bytes = b"http://www.w3.org/2003/05/soap-envelope") -> bytes:
    """`soap:Fault` com o código no lugar da versão: `Code/Value` no 1.2, `faultcode` no 1.1."""
    dentro = (
        b"<s:Code><s:Value>s:" + codigo + b"</s:Value></s:Code>"
        if b"2003" in ns
        else b"<faultcode>s:" + codigo + b"</faultcode>"
    )
    return (
        b'<s:Envelope xmlns:s="' + ns + b'"><s:Body><s:Fault>' + dentro + b"</s:Fault></s:Body>"
        b"</s:Envelope>"
    )


SOAP11 = b"http://schemas.xmlsoap.org/soap/envelope/"


@pytest.mark.parametrize(
    ("status", "corpo", "da_empresa"),
    [
        (403, b"<html>recusado</html>", True),
        (404, b"", True),
        (500, _fault(b"Sender"), True),
        (500, _fault(b"Client", SOAP11), True),
        (500, _fault(b"Client.Auth", SOAP11), True),
        (500, _fault(b"Receiver"), False),
        (500, _fault(b"Server", SOAP11), False),
        (503, b"<html>fora do ar</html>", False),
        (200, b"<html>manutencao</html>", False),
        (302, b"", False),
    ],
)
async def test_de_quem_fala_cada_resposta_fora_do_servico(
    status: int, corpo: bytes, da_empresa: bool
) -> None:
    """Sempre falha transitória; só a recusa ao pedido de quem chamou fica no circuito dele."""

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=corpo)

    with pytest.raises(ErroTransporte) as erro:
        await ClienteSefaz(transporte_contra(handler)).chamar(
            url=URL, xml_fiscal=b"<consStatServ/>", servico=servicos_soap.NFE_STATUS
        )
    assert isinstance(erro.value, FalhaDaEmpresa) is da_empresa


async def test_4xx_com_soap_segue_para_o_leitor_do_servico() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, content=RESPOSTA_OK)

    assert await transporte_contra(handler).enviar(url=URL, corpo=b"<x/>", timeout_s=1) == (
        RESPOSTA_OK
    )
