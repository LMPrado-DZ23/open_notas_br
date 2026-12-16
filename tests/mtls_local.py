"""AC de teste e servidor HTTPS local que **exige** certificado de cliente (mTLS).

Fica fora dos módulos de teste porque mais de um módulo usa (rotas e inventário) — importar de `test_x` em
`test_y` cria dependência entre testes.

Nada aqui toca a rede externa: o servidor escuta em `127.0.0.1`, porta efêmera, e a AC nasce no próprio
processo. Nenhum certificado real é lido; nenhum arquivo sai de `tmp_path`.

O servidor é TLS de verdade (`ssl.CERT_REQUIRED`), não dublê: se o cliente não apresentar certificado assinado
pela AC de teste, o aperto de mão falha e nada chega ao handler. Por isso "o servidor recebeu o certificado do
tenant" é prova do caminho real — `TransporteHTTP` → `httpx` → `SSLContext` montado pelo cofre.
"""

from __future__ import annotations

import ipaddress
import re
import ssl
import threading
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.certificates.cofre import OID_CNPJ
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import BestAvailableEncryption, pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CNPJ = "11222333000181"
SENHA = b"senha-de-teste-mtls"


def _der_utf8(texto: str) -> bytes:
    """OtherName como UTF8String (tag 0x0C), como o SAN ICP-Brasil carrega o CNPJ."""
    bruto = texto.encode("utf-8")
    return bytes([0x0C, len(bruto)]) + bruto


def _nome(cn: str) -> x509.Name:
    return x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "BR"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "AC de teste open_notas_br"),
            x509.NameAttribute(NameOID.COMMON_NAME, cn),
        ]
    )


class AcDeTeste:
    """Autoridade certificadora gerada no teste: assina o servidor local e os A1 dos tenants."""

    def __init__(self) -> None:
        self._chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        agora = datetime.now(UTC)
        self.certificado = (
            x509.CertificateBuilder()
            .subject_name(_nome("AC Raiz de Teste"))
            .issuer_name(_nome("AC Raiz de Teste"))
            .public_key(self._chave.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(agora - timedelta(days=1))
            .not_valid_after(agora + timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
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
                x509.SubjectKeyIdentifier.from_public_key(self._chave.public_key()), critical=False
            )
            .sign(self._chave, hashes.SHA256())
        )
        self.pem = self.certificado.public_bytes(serialization.Encoding.PEM)

    def _folha(
        self,
        *,
        cn: str,
        san: list[x509.GeneralName],
        uso: x509.ObjectIdentifier,
        dias: int,
    ) -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
        chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        agora = datetime.now(UTC)
        inicio = agora - timedelta(days=1) if dias > 0 else agora - timedelta(days=10)
        fim = agora + timedelta(days=dias) if dias > 0 else agora - timedelta(days=1)
        certificado = (
            x509.CertificateBuilder()
            .subject_name(_nome(cn))
            .issuer_name(self.certificado.subject)
            .public_key(chave.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(inicio)
            .not_valid_after(fim)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .add_extension(x509.ExtendedKeyUsage([uso]), critical=False)
            # Perfil de e-CNPJ (ADR 0040): sem o uso da chave declarado, o cofre recusa o A1.
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=True,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(chave.public_key()), critical=False
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self._chave.public_key()),
                critical=False,
            )
            .sign(self._chave, hashes.SHA256())
        )
        return certificado, chave

    def a1(
        self, *, cnpj: str = CNPJ, apelido: str = "tenant", dias: int = 30
    ) -> tuple[bytes, bytes]:
        """PFX de cliente (A1) do tenant e o DER do certificado, para comparar com o que o servidor viu."""
        certificado, chave = self._folha(
            cn=f"{apelido}:{cnpj}",
            san=[x509.OtherName(OID_CNPJ, _der_utf8(cnpj))],
            uso=ExtendedKeyUsageOID.CLIENT_AUTH,
            dias=dias,
        )
        pfx = pkcs12.serialize_key_and_certificates(
            name=apelido.encode(),
            key=chave,
            cert=certificado,
            cas=[self.certificado],
            encryption_algorithm=BestAvailableEncryption(SENHA),
        )
        return pfx, certificado.public_bytes(serialization.Encoding.DER)

    def servidor(self, pasta: Path) -> tuple[Path, Path]:
        """Certificado do servidor local (IP 127.0.0.1), gravado em `pasta` para o `ssl` ler."""
        certificado, chave = self._folha(
            cn="127.0.0.1",
            san=[x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")],
            uso=ExtendedKeyUsageOID.SERVER_AUTH,
            dias=30,
        )
        arquivo_cert = pasta / "servidor.pem"
        arquivo_chave = pasta / "servidor.key"
        arquivo_cert.write_bytes(certificado.public_bytes(serialization.Encoding.PEM))
        arquivo_chave.write_bytes(
            chave.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return arquivo_cert, arquivo_chave


@dataclass
class PedidoRecebido:
    caminho: str
    cabecalhos: dict[str, str]
    corpo: bytes
    certificado_cliente: bytes | None

    @property
    def acao(self) -> str | None:
        """A action como chegou: `action=` no Content-Type (SOAP 1.2) ou header `SOAPAction` (1.1)."""
        tipo = self.cabecalhos.get("Content-Type", "")
        if tipo.startswith("application/soap+xml"):
            achado = re.search(r'action="([^"]*)"', tipo)
            return achado.group(1) if achado else None
        bruto = self.cabecalhos.get("SOAPAction")
        return bruto.strip('"') if bruto is not None else None


@dataclass
class ServidorMTLS:
    """Servidor HTTPS em thread, `CERT_REQUIRED`, que guarda cada pedido e cada conexão aceita."""

    porta: int = 0
    pedidos: list[PedidoRecebido] = field(default_factory=list)
    #: Conexões TCP aceitas — inclusive as que falham no aperto de mão. Zero = ninguém tentou conectar.
    conexoes: int = 0
    falhas_tls: list[str] = field(default_factory=list)
    status_resposta: int = 500
    corpo_resposta: bytes = b""

    def url(self, caminho: str) -> str:
        return f"https://127.0.0.1:{self.porta}/{caminho.lstrip('/')}"


def iniciar(ac: AcDeTeste, pasta: Path) -> tuple[ServidorMTLS, ThreadingHTTPServer]:
    estado = ServidorMTLS()
    arquivo_cert, arquivo_chave = ac.servidor(pasta)
    contexto = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    contexto.minimum_version = ssl.TLSVersion.TLSv1_2
    contexto.verify_mode = ssl.CERT_REQUIRED
    contexto.load_verify_locations(cadata=ac.pem.decode())
    contexto.load_cert_chain(certfile=str(arquivo_cert), keyfile=str(arquivo_chave))

    class Manipulador(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            tamanho = int(self.headers.get("Content-Length", "0"))
            corpo = self.rfile.read(tamanho)
            conexao = self.connection
            assert isinstance(conexao, ssl.SSLSocket)
            estado.pedidos.append(
                PedidoRecebido(
                    caminho=self.path,
                    cabecalhos=dict(self.headers.items()),
                    corpo=corpo,
                    certificado_cliente=conexao.getpeercert(binary_form=True),
                )
            )
            self.send_response(estado.status_resposta)
            self.send_header("Content-Type", "application/soap+xml; charset=utf-8")
            self.send_header("Content-Length", str(len(estado.corpo_resposta)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(estado.corpo_resposta)

        def log_message(self, formato: str, *args: object) -> None:
            """Silencioso: o que importa fica em `estado.pedidos`."""

    class Servidor(ThreadingHTTPServer):
        daemon_threads = True

        def get_request(self):  # type: ignore[no-untyped-def]
            bruto, endereco = self.socket.accept()
            estado.conexoes += 1
            try:
                return contexto.wrap_socket(bruto, server_side=True), endereco
            except (ssl.SSLError, OSError) as exc:
                # Aperto de mão recusado (cliente sem certificado da AC): registra e fecha.
                estado.falhas_tls.append(type(exc).__name__)
                bruto.close()
                raise

    servidor = Servidor(("127.0.0.1", 0), Manipulador)
    estado.porta = servidor.server_address[1]
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    return estado, servidor


def confiar_na_ac(monkeypatch, ac: AcDeTeste) -> None:
    """O cliente passa a confiar na AC de teste **além** das raízes normais — verificação continua ligada.

    O cofre chama `_carregar_raizes_do_sistema(contexto)` ao montar o `ssl_context()`; aqui ele carrega também a
    AC do teste. `CERT_REQUIRED` e `check_hostname` seguem como o `create_default_context` define.
    """
    from app.certificates import cofre

    original = cofre._carregar_raizes_do_sistema

    def _raizes(contexto: ssl.SSLContext) -> int:
        contexto.load_verify_locations(cadata=ac.pem.decode())
        return original(contexto) + 1

    monkeypatch.setattr(cofre, "_carregar_raizes_do_sistema", _raizes)

    confiar_no_cofre(monkeypatch, ac)


def confiar_no_cofre(monkeypatch, ac: AcDeTeste) -> None:
    """O cofre confere a cadeia do A1 (ADR 0040): a AC de teste entra como raiz sintética, como a do `conftest`."""
    from app.certificates import icp_brasil
    from app.core.config import Settings

    repositorio_original = icp_brasil.repositorio

    def _repositorio(conf: Settings) -> icp_brasil.RepositorioDeConfianca:
        base = repositorio_original(conf)
        return replace(
            base,
            raizes=(*base.raizes, ac.certificado),
            raizes_sinteticas=(*base.raizes_sinteticas, ac.certificado),
        )

    monkeypatch.setattr(icp_brasil, "repositorio", _repositorio)
