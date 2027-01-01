"""Cofre do certificado digital A1 (.pfx/.p12).

Responsabilidades:

1. Abrir o PFX com a senha e extrair metadados úteis (CNPJ, razão social,
   validade, série, fingerprint).
2. Montar o contexto TLS de mTLS que a SEFIN exige.
3. Selar o PFX para persistência com AES-256-GCM, para que o arquivo em claro
   nunca toque o disco do serviço.

**Compromisso técnico declarado:** o `ssl` da biblioteca padrão só carrega
certificado de cliente a partir de **arquivo** (`SSLContext.load_cert_chain`). A chave
privada vai a esse arquivo **cifrada** (PKCS#8, PBES2 com AES-256), com uma senha sorteada
por contexto que só existe na memória. O diretório é privado (0700, arquivos 0600) e some
**antes** da primeira requisição. Se o processo morrer nesse meio-tempo, o que sobra no
disco é o certificado, que é público, e uma chave que ninguém abre.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import secrets
import ssl
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
)
from cryptography.hazmat.primitives.serialization.pkcs12 import load_key_and_certificates
from cryptography.x509.oid import NameOID

from app.certificates.titular import OID_CNPJ, Titular, titular_do_certificado
from notasbr.cadastros import buscar_cnpj, forma_cnpj, normalizar_cnpj

logger = logging.getLogger(__name__)


class ErroCertificado(Exception):
    """Certificado ilegível, vencido ou com senha errada.

    `codigo` é opcional e carrega o identificador do catálogo (`app/core/catalogo_erros.py`) quando o caso
    tem código estável — hoje, certificado vencido. Sem ele, o handler mantém o corpo antigo.
    """

    def __init__(self, mensagem: str, *, codigo: str | None = None) -> None:
        super().__init__(mensagem)
        self.codigo = codigo

    """Falha ao abrir ou usar o certificado A1."""


def _carregar_raizes_do_sistema(contexto: ssl.SSLContext) -> int:
    """Acrescenta as raízes do repositório do sistema ao contexto TLS.

    Motivo medido (auditoria §28): `ssl.create_default_context()` no Windows confia apenas no
    bundle do Python/OpenSSL, **não** no repositório do Windows. As cadeias do SVRS (que serve
    ~18 UFs) e da SEFAZ-SP sobem para raízes **ICP-Brasil**, ausentes desse bundle — o handshake
    falhava com `CERTIFICATE_VERIFY_FAILED` e parecia problema de credencial.

    Em plataformas sem `ssl.enum_certificates` (Linux), o `create_default_context` já usa a loja
    do sistema e esta função é inerte.

    Devolve quantas raízes foram carregadas, para log de diagnóstico.
    """
    if not hasattr(ssl, "enum_certificates"):
        return 0

    try:
        raizes = ssl.enum_certificates("ROOT")
    except OSError:
        return 0

    carregadas = 0
    for der, encoding, _trust in raizes:
        if encoding != "x509_asn":
            continue
        try:
            contexto.load_verify_locations(cadata=der)
            carregadas += 1
        except ssl.SSLError:
            # Certificado que o OpenSSL não aceita (algoritmo antigo, malformado): pular é
            # melhor que derrubar a emissão inteira por causa de uma raiz qualquer do sistema.
            continue
    return carregadas


@dataclass(frozen=True)
class CertificadoA1:
    """Certificado A1 desbloqueado em memória.

    Os campos PEM e DER e o CPF ficam fora do `repr` para que um `print` acidental de
    objeto nunca despeje material de chave nem dado pessoal em log.
    """

    #: CNPJ do e-CNPJ. `None` no e-CPF: o titular pessoa física está em `cpf`.
    cnpj: str | None
    razao_social: str | None
    emissor: str | None
    numero_serie: str | None
    valido_de: datetime
    valido_ate: datetime
    fingerprint_sha256: str
    _cert_pem: bytes = field(repr=False)
    _key_pem: bytes = field(repr=False)
    _cadeia_pem: tuple[bytes, ...] = field(default=(), repr=False)
    #: CPF do e-CPF (DOC-ICP-04, OID 2.16.76.1.3.1 ou serialNumber). Só o CPF: nascimento, NIS e RG não são lidos.
    cpf: str | None = field(default=None, repr=False)

    @property
    def titular(self) -> Titular | None:
        """Titular ICP-Brasil (CNPJ ou CPF), para quem emite por um ou por outro. Ver `titular.py`."""
        return titular_do_certificado(x509.load_pem_x509_certificate(self._cert_pem))

    # -- construção ----------------------------------------------------
    @classmethod
    def de_pfx(cls, pfx: bytes, senha: str | bytes | None = None) -> CertificadoA1:
        """Abre um PFX/P12 e devolve o certificado pronto para uso.

        Levanta :class:`ErroCertificado` para arquivo vazio, senha errada ou
        conteúdo que não é PKCS#12.
        """
        if not pfx:
            raise ErroCertificado("arquivo de certificado vazio")

        senha_bytes = senha.encode("utf-8") if isinstance(senha, str) else senha
        if senha_bytes == b"":
            senha_bytes = None

        try:
            chave, certificado, extras = load_key_and_certificates(pfx, senha_bytes)
        except ValueError as exc:
            raise ErroCertificado(
                "não foi possível abrir o certificado: senha incorreta ou arquivo "
                "que não é PKCS#12 (.pfx/.p12)"
            ) from exc

        if certificado is None or chave is None:
            raise ErroCertificado("o arquivo PKCS#12 não contém par de certificado e chave privada")

        cert_pem = certificado.public_bytes(Encoding.PEM)
        key_pem = chave.private_bytes(
            encoding=Encoding.PEM,
            format=PrivateFormat.PKCS8,
            encryption_algorithm=NoEncryption(),
        )
        cadeia = tuple(c.public_bytes(Encoding.PEM) for c in (extras or []))

        fingerprint = certificado.fingerprint(hashes.SHA256()).hex()
        titular = titular_do_certificado(certificado)
        cpf = titular.documento if titular is not None and titular.tipo == "CPF" else None
        # Titular conferido manda (CNPJ alfanumérico incluso); a leitura antiga fica só para o que não é ICP-Brasil.
        cnpj = (
            _extrair_cnpj(certificado) if titular is None else (None if cpf else titular.documento)
        )

        return cls(
            cnpj=cnpj,
            razao_social=_atributo(certificado, NameOID.COMMON_NAME),
            emissor=_atributo(certificado, NameOID.ORGANIZATION_NAME)
            or (certificado.issuer.rfc4514_string() or None),
            numero_serie=format(certificado.serial_number, "X"),
            valido_de=certificado.not_valid_before_utc,
            valido_ate=certificado.not_valid_after_utc,
            fingerprint_sha256=fingerprint,
            _cert_pem=cert_pem,
            _key_pem=key_pem,
            _cadeia_pem=cadeia,
            cpf=cpf,
        )

    # -- estado --------------------------------------------------------
    @property
    def expirado(self) -> bool:
        return datetime.now(UTC) >= self.valido_ate

    @property
    def dias_restantes(self) -> int:
        return (self.valido_ate - datetime.now(UTC)).days

    def saude(self) -> dict[str, object]:
        """Resumo seguro para expor na API — sem material de chave."""
        return {
            "cnpj": self.cnpj,
            "razao_social": self.razao_social,
            "emissor": self.emissor,
            "numero_serie": self.numero_serie,
            "valido_de": self.valido_de.isoformat(),
            "valido_ate": self.valido_ate.isoformat(),
            "dias_restantes": self.dias_restantes,
            "expirado": self.expirado,
            "fingerprint_sha256": self.fingerprint_sha256,
        }

    def material_para_assinatura(self) -> tuple[str, list[str]]:
        """Devolve ``(chave_privada_pem, [certificado_pem, *cadeia])``.

        Existe para o assinador XMLDSig e para mais nada. Não é serializável, não
        vai para resposta HTTP e não deve ser logado: é chave privada em claro.
        """
        return (
            self._key_pem.decode("ascii"),
            [self._cert_pem.decode("ascii"), *(p.decode("ascii") for p in self._cadeia_pem)],
        )

    def para_conferencia(self) -> tuple[x509.Certificate, tuple[x509.Certificate, ...], bytes]:
        """Certificado, cadeia que veio no PFX e a chave pública **derivada da chave privada** (SPKI, DER).

        A chave pública derivada existe para conferir o par: um PKCS#12 pode trazer chave de um certificado e
        certificado de outro, e quem assina com a chave errada só descobre na rejeição do autorizador.
        """
        folha = x509.load_pem_x509_certificate(self._cert_pem)
        extras = tuple(x509.load_pem_x509_certificate(pem) for pem in self._cadeia_pem)
        chave = load_pem_private_key(self._key_pem, password=None)
        spki = chave.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        return folha, extras, spki

    def impressao_arquivo(self) -> str:
        """SHA-256 do **DER** do certificado, para deduplicar uploads.

        Antes hasheava o PEM, que é a mesma informação com cabeçalho e base64: o valor não batia
        com o fingerprint que `openssl x509 -fingerprint` mostra, então comparar com ferramenta
        externa falhava sem motivo aparente.
        """
        der = x509.load_pem_x509_certificate(self._cert_pem).public_bytes(Encoding.DER)
        return hashlib.sha256(der).hexdigest()

    # -- uso -----------------------------------------------------------
    def ssl_context(self) -> ssl.SSLContext:
        """Contexto TLS de mTLS com o certificado de cliente carregado.

        A chave passa pelo disco só cifrada com senha de uso único (ver o topo do módulo).
        O contexto retornado já carrega o certificado em memória.
        """
        contexto = ssl.create_default_context()
        contexto.minimum_version = ssl.TLSVersion.TLSv1_2
        # `create_default_context` no Windows confia só no bundle do Python/OpenSSL, e as
        # cadeias do SVRS/SEFAZ-SP sobem para raízes ICP-Brasil: sem isto o handshake falha
        # com CERTIFICATE_VERIFY_FAILED. A função existia e nunca era chamada.
        carregadas = _carregar_raizes_do_sistema(contexto)
        if carregadas:
            logger.debug("raizes_do_sistema_carregadas", extra={"quantidade": carregadas})

        with _diretorio_privado() as pasta:
            arquivo_cert = pasta / "cert.pem"
            arquivo_chave = pasta / "key.pem"
            _escrever_privado(arquivo_cert, b"".join((self._cert_pem, *self._cadeia_pem)))
            chave_cifrada, senha = self._chave_cifrada()
            _escrever_privado(arquivo_chave, chave_cifrada)
            contexto.load_cert_chain(
                certfile=str(arquivo_cert), keyfile=str(arquivo_chave), password=senha
            )

        return contexto

    def _chave_cifrada(self) -> tuple[bytes, bytes]:
        """A chave em PKCS#8 cifrado e a senha, nova a cada chamada.

        A senha tem 256 bits sorteados: as 2.048 iterações padrão do PBKDF2 bastam, e cifrar e abrir custam menos de
        3 ms. Revalidar a chave RSA custaria 60 ms (2048 bits) a 500 ms (4096 bits), e `de_pfx` já a validou.
        """
        senha = secrets.token_hex(32).encode("ascii")
        chave = load_pem_private_key(
            self._key_pem, password=None, unsafe_skip_rsa_key_validation=True
        )
        cifrada = chave.private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, BestAvailableEncryption(senha)
        )
        return cifrada, senha


def _atributo(certificado: x509.Certificate, oid: x509.ObjectIdentifier) -> str | None:
    valores = certificado.subject.get_attributes_for_oid(oid)
    if not valores:
        return None
    valor = valores[0].value
    return str(valor).strip() or None


def _extrair_cnpj(certificado: x509.Certificate) -> str | None:
    """Busca o CNPJ no SAN (OID ICP-Brasil) e, na falta, no subject."""
    try:
        san = certificado.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        for outro in san.value.get_values_for_type(x509.OtherName):
            if outro.type_id == OID_CNPJ:
                # ICP-Brasil: o valor do OID 2.16.76.1.3.3 é o CNPJ (14 posições; alfanumérico desde a IN RFB 2.229).
                limpo = normalizar_cnpj(outro.value.decode("utf-8", errors="ignore"))
                if forma_cnpj(limpo):
                    return limpo
    except x509.ExtensionNotFound:
        pass

    for oid in (OID_CNPJ, NameOID.COMMON_NAME, NameOID.ORGANIZATION_NAME):
        valor = _atributo(certificado, oid)
        if not valor:
            continue
        achado = buscar_cnpj(valor)
        if achado:
            return achado

    return None


@contextmanager
def _diretorio_privado() -> Iterator[Path]:
    """Diretório temporário com permissão 0700, apagado ao sair."""
    with tempfile.TemporaryDirectory(prefix="notasbr-tls-") as bruto:
        pasta = Path(bruto)
        # chmod de diretório não é POSIX no Windows: sem efeito lá, essencial aqui.
        with contextlib.suppress(OSError, NotImplementedError):
            pasta.chmod(0o700)
        yield pasta


def _escrever_privado(caminho: Path, conteudo: bytes) -> None:
    """Escreve arquivo com permissão 0600 antes de gravar o conteúdo."""
    descritor = None
    try:
        descritor = caminho.open("wb")
        with contextlib.suppress(OSError, NotImplementedError):
            caminho.chmod(0o600)
        descritor.write(conteudo)
        descritor.flush()
    finally:
        if descritor is not None:
            descritor.close()


def selar_pfx(pfx: bytes, *, tenant_id: object, chave: bytes, senha: bytes | None = None) -> bytes:
    """Sela o PFX (e a senha, se houver) para persistência.

    Formato do conteúdo selado::

        tamanho_do_pfx(4 bytes, big-endian) + pfx + senha

    Prefixo de tamanho em vez de separador porque PFX é binário e contém `0x00` em
    qualquer posição — um separador de byte truncaria o certificado.

    O `aad` amarra o envelope ao tenant: um blob copiado para outra conta não abre.
    """
    from app.core.crypto import Cofre, aad_do_tenant

    corpo = len(pfx).to_bytes(4, "big") + pfx + (senha or b"")
    return Cofre(chave).selar(corpo, aad=aad_do_tenant(tenant_id))


def abrir_pfx(
    envelope: bytes, *, tenant_id: object, chave: bytes, tem_senha: bool = False
) -> tuple[bytes, bytes | None]:
    """Abre o envelope selado devolvendo ``(pfx, senha)``."""
    from app.core.crypto import Cofre, aad_do_tenant

    corpo = Cofre(chave).abrir(envelope, aad=aad_do_tenant(tenant_id))
    if len(corpo) < 4:
        raise ErroCertificado("envelope de certificado truncado")
    tamanho = int.from_bytes(corpo[:4], "big")
    if tamanho <= 0 or 4 + tamanho > len(corpo):
        raise ErroCertificado("envelope de certificado inconsistente")
    pfx = corpo[4 : 4 + tamanho]
    if not tem_senha:
        return pfx, None
    return pfx, (corpo[4 + tamanho :] or None)
