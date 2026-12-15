"""O mesmo `ClienteIntegraContador` faz várias chamadas sobre o transporte HTTP real com mTLS.

`escrever` e `reconciliar` chamam o cliente mais de uma vez (índice do período, envio, prova). O `async with
httpx.AsyncClient(transport=...)` de cada chamada fecha o transporte ao sair; o `AsyncHTTPTransport` (pool do
httpcore) aceita nova conexão depois disso. Prova com servidor TLS **local** (127.0.0.1), que exige
certificado de cliente; os certificados são gerados aqui por uma AC local de teste, sem nenhum certificado real,
e passam pela verificação estrita (`VERIFY_X509_STRICT`) dos dois lados, a do OpenSSL no Linux recente.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import ssl
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import httpx
import pytest
from app.integra_contador.catalogo import CONSULTAR_DECLARACOES
from app.integra_contador.cliente import (
    CacheDeTokens,
    ClienteIntegraContador,
    Credencial,
    Identificacao,
)
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def _gravar(
    diretorio: Path, nome: str, certificado: x509.Certificate, chave: ec.EllipticCurvePrivateKey
) -> tuple[Path, Path]:
    pem_cert = diretorio / f"{nome}.crt"
    pem_chave = diretorio / f"{nome}.key"
    pem_cert.write_bytes(certificado.public_bytes(serialization.Encoding.PEM))
    pem_chave.write_bytes(
        chave.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return pem_cert, pem_chave


def _nome(texto: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, texto)])


def _cadeia(diretorio: Path) -> dict[str, tuple[Path, Path]]:
    """AC local de teste e dois certificados finais emitidos por ela, com as extensões que a verificação estrita
    do OpenSSL exige (`VERIFY_X509_STRICT`, padrão do `create_default_context` do Python 3.13 em diante e das
    distribuições Linux recentes): AC com `keyCertSign` e identificadores de chave; certificado final sem `CA`,
    com uso de chave e uso estendido (servidor ou cliente). Autoassinado como certificado final é o que a
    verificação estrita recusa."""
    agora = dt.datetime.now(dt.UTC)
    chave_ac = ec.generate_private_key(ec.SECP256R1())
    ac = (
        x509.CertificateBuilder()
        .subject_name(_nome("ac-local-de-teste"))
        .issuer_name(_nome("ac-local-de-teste"))
        .public_key(chave_ac.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(agora - dt.timedelta(days=1))
        .not_valid_after(agora + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(chave_ac.public_key()), critical=False
        )
        .sign(chave_ac, hashes.SHA256())
    )
    pares = {"ac": _gravar(diretorio, "ac-local-de-teste", ac, chave_ac)}
    for nome, uso, nomes_alternativos in (
        (
            "servidor-local",
            ExtendedKeyUsageOID.SERVER_AUTH,
            [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))],
        ),
        ("contratante-de-teste", ExtendedKeyUsageOID.CLIENT_AUTH, None),
    ):
        chave = ec.generate_private_key(ec.SECP256R1())
        construtor = (
            x509.CertificateBuilder()
            .subject_name(_nome(nome))
            .issuer_name(ac.subject)
            .public_key(chave.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(agora - dt.timedelta(days=1))
            .not_valid_after(agora + dt.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(x509.ExtendedKeyUsage([uso]), critical=False)
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(chave.public_key()), critical=False
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(chave_ac.public_key()),
                critical=False,
            )
        )
        if nomes_alternativos:
            construtor = construtor.add_extension(
                x509.SubjectAlternativeName(nomes_alternativos), critical=False
            )
        pares[nome] = _gravar(diretorio, nome, construtor.sign(chave_ac, hashes.SHA256()), chave)
    return pares


class _Gateway(BaseHTTPRequestHandler):
    clientes_vistos: ClassVar[list[str]] = []

    def log_message(self, *_: object) -> None:  # sem barulho no teste
        return

    def do_POST(self) -> None:
        tamanho = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(tamanho)
        certificado = self.connection.getpeercert()  # type: ignore[attr-defined]  # socket TLS
        _Gateway.clientes_vistos.append(dict(x[0] for x in certificado["subject"])["commonName"])
        if self.path == "/authenticate":
            corpo = {"access_token": "a", "jwt_token": "j", "expires_in": 600}
        else:
            corpo = {"status": 200, "mensagens": [], "dados": json.dumps({"ok": self.path})}
        dados = json.dumps(corpo).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(dados)))
        self.end_headers()
        self.wfile.write(dados)


@pytest.fixture
def gateway_mtls(tmp_path: Path) -> Iterator[tuple[str, ssl.SSLContext]]:
    cadeia = _cadeia(tmp_path)
    cert_ac, _ = cadeia["ac"]
    contexto_servidor = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    contexto_servidor.load_cert_chain(*cadeia["servidor-local"])
    contexto_servidor.verify_mode = (
        ssl.CERT_REQUIRED
    )  # mTLS: sem certificado de cliente não conecta
    contexto_servidor.load_verify_locations(cert_ac)
    contexto_servidor.verify_flags |= ssl.VERIFY_X509_STRICT
    servidor = ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    servidor.socket = contexto_servidor.wrap_socket(servidor.socket, server_side=True)
    linha = threading.Thread(target=servidor.serve_forever, daemon=True)
    linha.start()
    contexto_cliente = ssl.create_default_context(cafile=str(cert_ac))
    # Explícito: no Python 3.12 do Windows a verificação estrita não é o padrão; no Linux recente, é.
    contexto_cliente.verify_flags |= ssl.VERIFY_X509_STRICT
    contexto_cliente.load_cert_chain(*cadeia["contratante-de-teste"])
    _Gateway.clientes_vistos = []
    try:
        yield f"https://127.0.0.1:{servidor.server_address[1]}", contexto_cliente
    finally:
        servidor.shutdown()
        servidor.server_close()
        linha.join(timeout=10)


async def test_mesmo_cliente_chama_varias_vezes_sobre_o_transporte_mtls(
    gateway_mtls: tuple[str, ssl.SSLContext],
) -> None:
    base, contexto = gateway_mtls
    transporte = httpx.AsyncHTTPTransport(
        verify=contexto
    )  # o mesmo tipo que `transporte_real` monta
    cliente = ClienteIntegraContador(
        Credencial("11222333000181", "k", "s"),
        transporte=transporte,
        cache=CacheDeTokens(),
        url_autenticacao=f"{base}/authenticate",
        url_gateway=f"{base}/gw",
    )
    contribuinte = Identificacao("11444777000161")
    for _ in range(3):
        resposta = await cliente.chamar(CONSULTAR_DECLARACOES, contribuinte=contribuinte, dados={})
        assert resposta.dados == {"ok": "/gw/Consultar"}
    # 1 autenticação + 3 consultas, todas com o certificado de cliente: o `aclose` do `AsyncClient` de cada
    # chamada fecha as conexões do pool do transporte, e a chamada seguinte abre outra (novo aperto de mão).
    assert _Gateway.clientes_vistos == ["contratante-de-teste"] * 4
