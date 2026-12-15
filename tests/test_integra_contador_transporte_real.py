"""O mesmo `ClienteIntegraContador` faz várias chamadas sobre o transporte HTTP real com mTLS.

`escrever` e `reconciliar` chamam o cliente mais de uma vez (índice do período, envio, prova). O `async with
httpx.AsyncClient(transport=...)` de cada chamada fecha o transporte ao sair; o `AsyncHTTPTransport` (pool do
httpcore) aceita nova conexão depois disso. Prova com servidor TLS **local** (127.0.0.1), que exige
certificado de cliente; os certificados são gerados aqui, autoassinados, sem nenhum certificado real.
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
from cryptography.x509.oid import NameOID


def _par(diretorio: Path, nome: str, *, servidor: bool) -> tuple[Path, Path]:
    chave = ec.generate_private_key(ec.SECP256R1())
    sujeito = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, nome)])
    agora = dt.datetime.now(dt.UTC)
    construtor = (
        x509.CertificateBuilder()
        .subject_name(sujeito)
        .issuer_name(sujeito)
        .public_key(chave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(agora - dt.timedelta(days=1))
        .not_valid_after(agora + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    )
    if servidor:
        construtor = construtor.add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
    certificado = construtor.sign(chave, hashes.SHA256())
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
    cert_servidor, chave_servidor = _par(tmp_path, "servidor-local", servidor=True)
    cert_cliente, chave_cliente = _par(tmp_path, "contratante-de-teste", servidor=False)
    contexto_servidor = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    contexto_servidor.load_cert_chain(cert_servidor, chave_servidor)
    contexto_servidor.verify_mode = (
        ssl.CERT_REQUIRED
    )  # mTLS: sem certificado de cliente não conecta
    contexto_servidor.load_verify_locations(cert_cliente)
    servidor = ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    servidor.socket = contexto_servidor.wrap_socket(servidor.socket, server_side=True)
    linha = threading.Thread(target=servidor.serve_forever, daemon=True)
    linha.start()
    contexto_cliente = ssl.create_default_context(cafile=str(cert_servidor))
    contexto_cliente.load_cert_chain(cert_cliente, chave_cliente)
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
