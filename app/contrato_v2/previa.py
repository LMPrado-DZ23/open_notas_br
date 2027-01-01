"""Papel de treino (`POST /v2/{modelo}/previa`): o que separa o XML da prévia de um documento fiscal.

O XML é montado, assinado e validado no XSD como o da emissão, com um certificado descartável gerado neste processo: a
instalação não precisa de A1, e assinatura que nenhum autorizador aceita não vale nada. Antes de imprimir, `para_impresso`
tira a assinatura e troca o que levaria a um documento de verdade:

- **chave**: o `AAMM` vira `AA00`. Não há mês 00 em data de emissão, e a chave de um documento real repete o ano e o mês
  do `dhEmi` (MOC 7.0, regra 502): nenhum documento autorizado, de ninguém, pode ter esta chave. O DV é recalculado;
- **QR Code**: endereço do domínio `.invalid`, reservado pela RFC 2606, que não resolve em lugar nenhum.

O XML só existe em memória, para o gerador do PDF: nenhuma rota o devolve.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    pkcs12,
)
from cryptography.x509.oid import NameOID
from lxml import etree

from app.certificates.cofre import CertificadoA1
from app.core.xml_seguro import ler_xml_externo
from notasbr.chave import dv_modulo11

#: O que o QR Code da prévia leva no lugar do endereço de consulta.
URL_QR_PREVIA = "https://previa.invalid/sem-valor-fiscal"
_QR_CODES = ("qrCode", "qrCodCTe", "qrCodMDFe")


@lru_cache(maxsize=1)
def certificado_descartavel() -> CertificadoA1:
    """Par de chaves autoassinado, só em memória, sem titular: não é ICP-Brasil e não sai deste processo."""
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nome = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PREVIA SEM VALOR FISCAL")])
    agora = datetime.now(UTC)
    certificado = (
        x509.CertificateBuilder()
        .subject_name(nome)
        .issuer_name(nome)
        .public_key(chave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(agora - timedelta(days=1))
        .not_valid_after(agora + timedelta(days=3650))
        .sign(chave, hashes.SHA256())
    )
    senha = b"descartavel"
    pfx = pkcs12.serialize_key_and_certificates(
        b"previa", chave, certificado, None, BestAvailableEncryption(senha)
    )
    return CertificadoA1.de_pfx(pfx, senha)


def chave_de_previa(chave: str) -> str:
    """A chave de 44 posições com o mês 00 e o DV refeito."""
    base = f"{chave[:4]}00{chave[6:43]}"
    return base + dv_modulo11(base)


def para_impresso(assinado: bytes) -> bytes:
    """O XML de NF-e, NFC-e, CT-e ou MDF-e que vai ao gerador do PDF: sem assinatura, com a chave e o QR da prévia."""
    achada = re.search(rb'Id="(?:NFe|CTe|MDFe)([0-9A-Z]{44})"', assinado)
    assert achada is not None  # validado no XSD
    antiga = achada[1].decode()
    nova = chave_de_previa(antiga)
    raiz = ler_xml_externo(assinado.replace(antiga.encode(), nova.encode()))
    for elemento in list(raiz.iter("{*}*")):
        nome = etree.QName(elemento).localname
        if nome == "Signature":
            pai = elemento.getparent()
            assert pai is not None  # a assinatura é filha da raiz do documento
            pai.remove(elemento)
        elif nome == "cDV":
            elemento.text = nova[-1]
        elif nome in _QR_CODES:
            elemento.text = URL_QR_PREVIA
    return etree.tostring(raiz, xml_declaration=True, encoding="UTF-8")


__all__ = ["URL_QR_PREVIA", "certificado_descartavel", "chave_de_previa", "para_impresso"]
