"""Assinatura do QR Code em contingência: RSA-SHA1 (PKCS#1 v1.5), em Base64, com o A1 do cofre.

- CT-e e MDF-e (`sign`): MOC MDF-e 3.00b §9.2.2, "assinatura digital no padrão RSA SHA-1 (Base64) do valor do
  parâmetro chMDFe (chave de acesso com 44 caracteres) a partir do certificado digital que assina o MDFe"; o MOC
  CT-e 4.00 §9.2.2 é igual.
- NFC-e off-line, QR Code versão 3 (NT 2025.001 §02.1 e §04; Manual de Padrões Técnicos do DANFE NFC-e e QR Code
  v6.0 §4.4.2, Tabela 7, 8º parâmetro): "Assinatura digital da concatenação dos parâmetros de 1 a 7, mantendo os
  separadores", "no padrão RSA SHA-1 (Base64), com o mesmo certificado digital que assina a NFC-e".

O algoritmo é o dos manuais (o mesmo RSA-SHA1 da assinatura XML de todos os DF-e), não escolha nossa.

A chave privada sai do cofre só pelo `material_para_assinatura()` e não é guardada em lugar nenhum.
"""

from __future__ import annotations

import base64

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.certificates.cofre import CertificadoA1


class ErroAssinaturaChave(ValueError):
    """Certificado sem chave RSA: o `sign` do manual não pode ser produzido."""


def assinar_texto(conteudo: str, certificado: CertificadoA1) -> str:
    """Base64 da assinatura RSA-SHA1 (PKCS#1 v1.5) de `conteudo` (ASCII), com a chave privada do A1."""
    chave_pem, _cadeia = certificado.material_para_assinatura()
    privada = serialization.load_pem_private_key(chave_pem.encode("ascii"), password=None)
    if not isinstance(privada, rsa.RSAPrivateKey):
        raise ErroAssinaturaChave("a assinatura do QR Code exige certificado com chave RSA")
    # RSA-SHA1 porque os manuais o fixam (MOC MDF-e 3.00b §9.2.2; MOC CT-e 4.00 §9.2.2; DANFE NFC-e v6.0 §4.4.2).
    assinatura = privada.sign(conteudo.encode("ascii"), padding.PKCS1v15(), hashes.SHA1())  # nosec B303
    return base64.b64encode(assinatura).decode("ascii")


def assinar_chave(chave: str, certificado: CertificadoA1) -> str:
    """`sign` do CT-e e do MDF-e: a assinatura dos 44 caracteres da chave."""
    return assinar_texto(chave, certificado)


__all__ = ["ErroAssinaturaChave", "assinar_chave", "assinar_texto"]
