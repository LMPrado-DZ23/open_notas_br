"""Conferência do A1 contra a ICP-Brasil: cadeia, validade de cada elo, uso da chave, CNPJ e par de chaves.

Antes desta conferência o cofre aceitava qualquer PKCS#12 que abrisse com a senha: um autoassinado com o CNPJ de
outra empresa no SAN era guardado e assinava nota (MASTER_MISSION_V7 §11, ADR 0040).

**Repositório de confiança.** As âncoras são as raízes do pacote oficial das ACs credenciadas
(`ACcompactado.zip`, AC Raiz/ITI), cujo SHA-512 é conferido contra o valor configurado antes de qualquer leitura:
pacote trocado ou corrompido não vira âncora. As demais ACs do pacote formam o conjunto de intermediárias, usado
quando o PFX não traz a cadeia. Certificado com algoritmo de chave que a biblioteca não conhece (a v7 do pacote
usa um OID próprio) fica de fora — não dá para conferir assinatura com chave que não se lê.

**Raiz sintética** (desenvolvimento e teste) só entra por `CERTIFICADO_RAIZES_SINTETICAS_PEM`, escrita no ambiente,
e é recusada com `ENVIRONMENT=production`.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from cryptography.x509.oid import ExtendedKeyUsageOID

from app.certificates.cofre import OID_CNPJ, ErroCertificado
from app.core.catalogo_erros import CodigoErro
from app.core.config import Settings
from notasbr.cadastros import cnpj_valido

logger = logging.getLogger(__name__)

RAIZ_DO_PROJETO = Path(__file__).resolve().parents[2]
#: ICP-Brasil não passa de raiz → AC de 1º nível → AC de 2º nível → titular. Folga para AC de 3º nível.
PROFUNDIDADE_MAXIMA = 6

_TAGS_DE_TEXTO = {0x04, 0x0C, 0x13, 0x16}  # OCTET STRING, UTF8String, PrintableString, IA5String
_RE_CNPJ_SAN = re.compile(r"[0-9A-Z]{12}[0-9]{2}")


class ErroRepositorioICP(RuntimeError):
    """Repositório de confiança ausente, adulterado ou mal configurado. Falha de operação, não do cliente."""


class ErroCadeia(ErroCertificado):
    """O certificado não sobe até uma raiz ICP-Brasil confiável, ou um elo não serve para o uso."""

    def __init__(self, mensagem: str) -> None:
        super().__init__(mensagem, codigo=str(CodigoErro.CERTIFICADO_CADEIA_INVALIDA))


@dataclass(frozen=True)
class RepositorioDeConfianca:
    raizes: tuple[x509.Certificate, ...]
    intermediarias: tuple[x509.Certificate, ...]
    #: Raízes que vieram da configuração sintética (só fora de produção).
    raizes_sinteticas: tuple[x509.Certificate, ...]


def _ler_certificado(bruto: bytes) -> x509.Certificate:
    if bruto.lstrip().startswith(b"-----BEGIN"):
        return x509.load_pem_x509_certificate(bruto)
    return x509.load_der_x509_certificate(bruto)


def _chave_legivel(certificado: x509.Certificate) -> bool:
    try:
        certificado.public_key()
    except UnsupportedAlgorithm:
        return False
    return True


def _emitido_por(certificado: x509.Certificate, emissor: x509.Certificate) -> bool:
    """Nome do emissor confere **e** a assinatura bate com a chave do candidato."""
    try:
        certificado.verify_directly_issued_by(emissor)
    except (ValueError, TypeError, InvalidSignature, UnsupportedAlgorithm):
        return False
    return True


def _autoassinado(certificado: x509.Certificate) -> bool:
    return certificado.subject == certificado.issuer and _emitido_por(certificado, certificado)


def _do_pacote(caminho: Path, sha512_esperado: str) -> list[x509.Certificate]:
    if not caminho.is_file():
        raise ErroRepositorioICP(f"pacote de ACs da ICP-Brasil não encontrado em {caminho}")
    bruto = caminho.read_bytes()
    obtido = hashlib.sha512(bruto).hexdigest()
    if not sha512_esperado or not hmac.compare_digest(obtido, sha512_esperado.strip().lower()):
        raise ErroRepositorioICP(
            "SHA-512 do pacote de ACs da ICP-Brasil não confere com CERTIFICADO_ICP_PACOTE_SHA512: "
            "pacote trocado ou corrompido não vira âncora de confiança"
        )
    certificados: list[x509.Certificate] = []
    with zipfile.ZipFile(caminho) as pacote:
        for nome in pacote.namelist():
            certificados.append(_ler_certificado(pacote.read(nome)))
    return certificados


def _sinteticas(pem: str) -> list[x509.Certificate]:
    return list(x509.load_pem_x509_certificates(pem.encode("ascii")))


@lru_cache(maxsize=4)
def _montar(
    caminho: str, sha512: str, sinteticas_pem: str, producao: bool
) -> RepositorioDeConfianca:
    if sinteticas_pem.strip() and producao:
        raise ErroRepositorioICP(
            "CERTIFICADO_RAIZES_SINTETICAS_PEM não é permitida com ENVIRONMENT=production: "
            "raiz sintética só existe para desenvolvimento e teste"
        )
    arquivo = Path(caminho)
    if not arquivo.is_absolute():
        arquivo = RAIZ_DO_PROJETO / arquivo
    oficiais = _do_pacote(arquivo, sha512)
    extras = _sinteticas(sinteticas_pem) if sinteticas_pem.strip() else []

    raizes: list[x509.Certificate] = []
    intermediarias: list[x509.Certificate] = []
    ilegiveis = 0
    for certificado in [*oficiais, *extras]:
        if not _chave_legivel(certificado):
            ilegiveis += 1
            continue
        (raizes if _autoassinado(certificado) else intermediarias).append(certificado)
    sinteticas = tuple(r for r in raizes if r in extras)
    if sinteticas:
        logger.warning("icp_raiz_sintetica_configurada", extra={"quantidade": len(sinteticas)})
    if ilegiveis:
        logger.info("icp_certificados_com_chave_ilegivel", extra={"quantidade": ilegiveis})
    if not raizes:
        raise ErroRepositorioICP("o repositório de confiança não tem nenhuma raiz utilizável")
    return RepositorioDeConfianca(
        raizes=tuple(raizes), intermediarias=tuple(intermediarias), raizes_sinteticas=sinteticas
    )


def repositorio(conf: Settings) -> RepositorioDeConfianca:
    """Repositório de confiança da configuração, montado uma vez por combinação de parâmetros."""
    return _montar(
        conf.certificado_icp_pacote,
        conf.certificado_icp_pacote_sha512,
        conf.certificado_raizes_sinteticas_pem,
        conf.is_production,
    )


def _cnpj_do_san(certificado: x509.Certificate) -> str | None:
    """CNPJ do `otherName` 2.16.76.1.3.3, lido pelo DER (tag + tamanho curto + texto)."""
    try:
        san = certificado.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return None
    for outro in san.get_values_for_type(x509.OtherName):
        if outro.type_id != OID_CNPJ:
            continue
        valor = outro.value
        if len(valor) < 2 or valor[0] not in _TAGS_DE_TEXTO or valor[1] != len(valor) - 2:
            continue
        texto = valor[2:].decode("ascii", errors="replace").strip().upper()
        if _RE_CNPJ_SAN.fullmatch(texto) and cnpj_valido(texto):
            return texto
    return None


def _conferir_folha(folha: x509.Certificate) -> None:
    try:
        basicas = folha.extensions.get_extension_for_class(x509.BasicConstraints).value
    except x509.ExtensionNotFound:
        basicas = None
    if basicas is not None and basicas.ca:
        raise ErroCadeia("o certificado enviado é de autoridade certificadora, não de titular")
    try:
        uso = folha.extensions.get_extension_for_class(x509.KeyUsage).value
    except x509.ExtensionNotFound as exc:
        raise ErroCadeia("o certificado não declara o uso da chave (keyUsage)") from exc
    if not uso.digital_signature:
        raise ErroCadeia("o uso da chave do certificado não inclui assinatura digital")
    try:
        estendido = folha.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    except x509.ExtensionNotFound:
        estendido = None
    if estendido is not None and ExtendedKeyUsageOID.CLIENT_AUTH not in estendido:
        raise ErroCadeia(
            "o uso estendido da chave não inclui autenticação de cliente, exigida na conexão com o autorizador"
        )
    if _cnpj_do_san(folha) is None:
        raise ErroCadeia(
            "o certificado não traz CNPJ válido no campo ICP-Brasil 2.16.76.1.3.3 do nome alternativo: "
            "não é e-CNPJ"
        )


def _conferir_ac(ac: x509.Certificate, *, abaixo: int) -> None:
    """`abaixo` = quantas ACs intermediárias existem entre esta AC e o titular."""
    try:
        basicas = ac.extensions.get_extension_for_class(x509.BasicConstraints).value
    except x509.ExtensionNotFound as exc:
        raise ErroCadeia(f"a AC {ac.subject.rfc4514_string()} não se declara AC") from exc
    if not basicas.ca:
        raise ErroCadeia(f"o emissor {ac.subject.rfc4514_string()} não é AC")
    if basicas.path_length is not None and abaixo > basicas.path_length:
        raise ErroCadeia(
            f"a AC {ac.subject.rfc4514_string()} não pode ter ACs abaixo dela nesta profundidade"
        )
    try:
        uso = ac.extensions.get_extension_for_class(x509.KeyUsage).value
    except x509.ExtensionNotFound:
        return
    if not uso.key_cert_sign:
        raise ErroCadeia(
            f"a AC {ac.subject.rfc4514_string()} não tem uso de chave para assinar certificado"
        )


def _conferir_validade(elo: x509.Certificate, agora: datetime, *, folha: bool) -> None:
    if agora < elo.not_valid_before_utc:
        raise ErroCadeia(f"{elo.subject.rfc4514_string()} ainda não é válido")
    # Titular vencido segue a regra de sempre: entra sinalizado no envio e é recusado no uso (`service`).
    if not folha and agora >= elo.not_valid_after_utc:
        raise ErroCadeia(f"a AC {elo.subject.rfc4514_string()} da cadeia está vencida")


def construir_cadeia(
    folha: x509.Certificate,
    extras: tuple[x509.Certificate, ...],
    confianca: RepositorioDeConfianca,
) -> tuple[x509.Certificate, ...]:
    """Cadeia do titular até uma raiz confiável: `(folha, ..., raiz)`.

    Intermediária vem primeiro do que o PFX trouxe, depois do pacote oficial. A raiz **sempre** vem do repositório:
    raiz embutida no PFX não é âncora — se fosse, qualquer um traria a própria.
    """
    cadeia = [folha]
    atual = folha
    candidatas = [*extras, *confianca.intermediarias]
    for _ in range(PROFUNDIDADE_MAXIMA):
        raiz = next((r for r in confianca.raizes if _emitido_por(atual, r)), None)
        if raiz is not None:
            cadeia.append(raiz)
            return tuple(cadeia)
        proxima = next(
            (c for c in candidatas if c not in cadeia and _emitido_por(atual, c)),
            None,
        )
        if proxima is None:
            raise ErroCadeia(
                f"o emissor {atual.issuer.rfc4514_string()} não sobe até uma raiz ICP-Brasil confiável"
            )
        cadeia.append(proxima)
        atual = proxima
    raise ErroCadeia("a cadeia do certificado é mais longa do que a ICP-Brasil admite")


def chave_corresponde(folha: x509.Certificate, chave_publica_do_par: bytes) -> bool:
    """`chave_publica_do_par` = SubjectPublicKeyInfo (DER) derivado da chave privada do PFX."""
    return hmac.compare_digest(
        folha.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo),
        chave_publica_do_par,
    )


def conferir_cadeia(
    folha: x509.Certificate,
    extras: tuple[x509.Certificate, ...],
    *,
    chave_publica_do_par: bytes,
    confianca: RepositorioDeConfianca,
    agora: datetime,
) -> tuple[x509.Certificate, ...]:
    """Confere par de chaves, titular, cadeia, ACs e validade de cada elo. Levanta `ErroCadeia`."""
    if not chave_corresponde(folha, chave_publica_do_par):
        raise ErroCadeia("a chave privada do arquivo não corresponde ao certificado")
    _conferir_folha(folha)
    cadeia = construir_cadeia(folha, extras, confianca)
    for posicao, elo in enumerate(cadeia):
        _conferir_validade(elo, agora, folha=posicao == 0)
        if posicao:
            _conferir_ac(elo, abaixo=posicao - 1)
    return cadeia


__all__ = [
    "ErroCadeia",
    "ErroRepositorioICP",
    "RepositorioDeConfianca",
    "conferir_cadeia",
    "construir_cadeia",
    "repositorio",
]
