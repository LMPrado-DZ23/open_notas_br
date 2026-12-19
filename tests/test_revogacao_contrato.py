"""Consulta de LCR: o que não dá para conferir é `INDETERMINADA` com motivo, nunca erro 500, e a conexão vai ao endereço
que a proteção contra SSRF validou."""

from __future__ import annotations

import asyncio
import ssl
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from app.certificates import revogacao
from app.certificates.cofre import CertificadoA1
from app.certificates.revogacao import SituacaoRevogacao
from app.certificates.titular import OID_DADOS_PF, Titular
from app.webhooks import service as webhooks
from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from cryptography.x509.oid import NameOID

from tests.icp_sintetica import CPF, PADRAO, campo_pf, chave_rsa
from tests.test_cofre_icp_brasil import (  # noqa: F401 - fixture
    URL_LCR,
    _a1,
    _conf,
    _der,
    transporte,
)

PUBLICO = "93.184.216.34"
PUBLICO_V6 = "2606:2800:220:1:248:1893:25c8:1946"


async def _consultar(url: str = URL_LCR) -> revogacao.Resultado:
    titular = PADRAO.titular(chave_rsa(), lcr=(url,))
    return await revogacao.consultar(titular, PADRAO.ac, conf=_conf(), agora=datetime.now(UTC))


@pytest.mark.parametrize(
    "erro",
    [
        UnsupportedAlgorithm("algoritmo exótico"),
        TypeError("chave de acordo, não de assinatura"),
        ValueError("extensão malformada"),
        x509.DuplicateExtension("repetida", x509.ObjectIdentifier("1.2.3")),
        x509.UnsupportedGeneralNameType("nome desconhecido"),
    ],
    ids=lambda e: type(e).__name__,
)
async def test_lcr_que_a_biblioteca_nao_confere_e_indeterminada(
    transporte,  # noqa: F811
    monkeypatch,
    erro: Exception,
) -> None:
    transporte.respostas[URL_LCR] = _der(PADRAO.lcr())

    def recusar(*_: object) -> None:
        raise erro

    monkeypatch.setattr(revogacao, "_conferir_lcr", recusar)
    resultado = await _consultar()
    assert (resultado.situacao, resultado.motivo) == (
        SituacaoRevogacao.INDETERMINADA,
        "lcr_nao_verificavel",
    )


@pytest.mark.parametrize(
    ("url", "motivo"),
    [
        ("http://[::1/ac.crl", "endereco_recusado"),
        ("http://ac.example:porta/ac.crl", "endereco_invalido"),
        ("http://ac.example/a\x01.crl", "endereco_invalido"),
    ],
)
async def test_endereco_malformado_e_indeterminada(monkeypatch, url: str, motivo: str) -> None:
    """O primeiro quebra o `urlsplit`; os outros, só o cliente HTTP (`httpx.InvalidURL`, que não é `HTTPError`)."""
    monkeypatch.setattr(revogacao, "transporte", revogacao.baixar_http)
    resultado = await _consultar(url)
    assert (resultado.situacao, resultado.motivo) == (
        SituacaoRevogacao.INDETERMINADA,
        motivo,
    )


def test_webhook_com_url_que_nao_se_le_e_recusado() -> None:
    with pytest.raises(webhooks.ErroWebhook, match="malformada"):
        webhooks.validar_destino("http://[::1/hook")


async def test_lcr_com_ponto_de_distribuicao_relativo_nao_prova_o_escopo(
    transporte,  # noqa: F811
) -> None:
    relativo = x509.RelativeDistinguishedName([x509.NameAttribute(NameOID.COMMON_NAME, "parte 2")])
    escopo = x509.IssuingDistributionPoint(
        full_name=None,
        relative_name=relativo,
        only_contains_user_certs=False,
        only_contains_ca_certs=False,
        only_some_reasons=None,
        indirect_crl=False,
        only_contains_attribute_certs=False,
    )
    transporte.respostas[URL_LCR] = _der(PADRAO.lcr(extensoes=[(escopo, True)]))
    resultado = await _consultar()
    assert (resultado.situacao, resultado.motivo) == (
        SituacaoRevogacao.INDETERMINADA,
        "lcr_fora_do_escopo",
    )


def test_repr_do_e_cpf_nao_mostra_o_cpf() -> None:
    chave = chave_rsa()
    a1: CertificadoA1 = _a1(
        PADRAO.titular(chave, cnpj=None, san_valor=campo_pf(), san_oid=OID_DADOS_PF), chave
    )
    assert a1.cpf == CPF
    assert a1.titular == Titular("CPF", CPF)
    for texto in (repr(a1), repr(a1.titular), f"{a1}"):
        assert CPF not in texto


# -- conexão no endereço validado -------------------------------------------------------------------------------------


@pytest.fixture
def conexoes(monkeypatch) -> list[httpx.Request]:
    """O que chega à camada que abre a conexão; `respostas` por host do pedido."""
    feitas: list[httpx.Request] = []

    async def abrir(_self, request: httpx.Request) -> httpx.Response:
        feitas.append(request)
        if request.url.host == PUBLICO_V6:
            raise httpx.ConnectError("sem rota IPv6")
        return httpx.Response(200, content=b"lcr")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", abrir)
    monkeypatch.setattr(webhooks, "getproxies", dict)
    return feitas


def _dns(monkeypatch, *respostas: list[str]) -> None:
    fila = list(respostas)

    async def resolver(_host: str) -> list[str]:
        return fila.pop(0)

    monkeypatch.setattr(webhooks, "resolver_nome", resolver)


def _pedido(url: str = URL_LCR) -> revogacao.Pedido:
    return revogacao.Pedido(url=url, limite_bytes=1000, timeout_s=5)


async def test_conexao_vai_ao_endereco_validado_com_o_nome_do_destino(
    conexoes, monkeypatch
) -> None:
    _dns(monkeypatch, [PUBLICO])
    assert await revogacao.baixar_http(_pedido()) == b"lcr"
    (feita,) = conexoes
    assert feita.url.host == PUBLICO
    assert feita.headers["host"] == "lcr.ac-sintetica.example"
    # É com ele que o certificado TLS do destino é conferido.
    assert feita.extensions["sni_hostname"] == "lcr.ac-sintetica.example"


async def test_nome_que_troca_para_interno_depois_da_validacao_nao_conecta(
    conexoes, monkeypatch
) -> None:
    """DNS rebinding: público na validação, metadados da nuvem na conexão."""
    monkeypatch.setattr(revogacao, "transporte", revogacao.baixar_http)
    _dns(monkeypatch, [PUBLICO], ["169.254.169.254"])
    resultado = await _consultar()
    assert (resultado.situacao, resultado.motivo) == (
        SituacaoRevogacao.INDETERMINADA,
        "indisponivel",
    )
    assert conexoes == []


async def test_tenta_o_endereco_seguinte_quando_o_primeiro_nao_abre(conexoes, monkeypatch) -> None:
    _dns(monkeypatch, [PUBLICO_V6, PUBLICO])
    assert await revogacao.baixar_http(_pedido()) == b"lcr"
    assert [f.url.host for f in conexoes] == [PUBLICO_V6, PUBLICO]


@pytest.mark.parametrize("respostas", [[], [PUBLICO_V6]], ids=["nao-resolve", "nao-abre"])
async def test_sem_endereco_que_abra_e_falha_de_conexao(
    conexoes, monkeypatch, respostas: list[str]
) -> None:
    _dns(monkeypatch, respostas)
    with pytest.raises(httpx.ConnectError):
        await revogacao.baixar_http(_pedido())


async def test_endereco_literal_nao_passa_pelo_dns(conexoes, monkeypatch) -> None:
    _dns(monkeypatch)
    assert await revogacao.baixar_http(_pedido(f"http://{PUBLICO}/ac.crl")) == b"lcr"
    with pytest.raises(httpx.ConnectError):
        await revogacao.baixar_http(_pedido("http://127.0.0.1/ac.crl"))
    assert [f.url.host for f in conexoes] == [PUBLICO]


@pytest.mark.parametrize(
    ("proxies", "fixado"),
    [({}, True), ({"no": "localhost"}, True), ({"https": "http://proxy:3128"}, False)],
)
def test_com_proxy_de_saida_quem_resolve_o_nome_e_o_proxy(
    monkeypatch, proxies: dict[str, str], fixado: bool
) -> None:
    monkeypatch.setattr(webhooks, "getproxies", lambda: proxies)
    assert (webhooks.transporte_de_saida() is not None) is fixado


async def test_tls_confere_o_certificado_pelo_nome_e_nao_pelo_endereco(
    monkeypatch, tmp_path
) -> None:
    """Servidor TLS local com certificado de `destino.example`: passa com o nome dele e falha com outro."""
    chave = chave_rsa()
    emissor = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "destino.example")])
    agora = datetime.now(UTC)
    certificado = (
        x509.CertificateBuilder()
        .subject_name(emissor)
        .issuer_name(emissor)
        .public_key(chave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(agora - timedelta(days=1))
        .not_valid_after(agora + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("destino.example")]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(chave, hashes.SHA256())
    )
    pem = tmp_path / "servidor.pem"
    pem.write_bytes(
        certificado.public_bytes(Encoding.PEM)
        + chave.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    )
    do_servidor = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    do_servidor.load_cert_chain(pem)

    async def responder(leitor: asyncio.StreamReader, escritor: asyncio.StreamWriter) -> None:
        pedido = await leitor.readuntil(b"\r\n\r\n")
        corpo = next(linha for linha in pedido.split(b"\r\n") if linha.lower().startswith(b"host:"))
        escritor.write(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: %d\r\n\r\n%s"
            % (len(corpo), corpo)
        )
        await escritor.drain()
        escritor.close()

    servidor = await asyncio.start_server(responder, "127.0.0.1", 0, ssl=do_servidor)
    porta = servidor.sockets[0].getsockname()[1]
    _dns(monkeypatch, ["127.0.0.1"], ["127.0.0.1"])
    monkeypatch.setattr(webhooks, "_recusar_se_interno", lambda *_, **__: None)
    confianca = ssl.create_default_context(cafile=str(pem))
    async with (
        servidor,
        httpx.AsyncClient(transport=webhooks._TransporteFixado(verify=confianca)) as cliente,
    ):
        resposta = await cliente.get(f"https://destino.example:{porta}/")
        assert resposta.text.lower() == f"host: destino.example:{porta}"
        with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
            await cliente.get(f"https://outro.example:{porta}/")
