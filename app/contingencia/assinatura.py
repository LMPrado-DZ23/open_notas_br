"""`sign` do QR Code em contingência: assinatura RSA-SHA1 da chave de acesso, em Base64.

MOC MDF-e 3.00b §9.2.2: "sign assinatura digital no padrão RSA SHA-1 (Base64) do valor do parâmetro chMDFe (chave
de acesso com 44 caracteres) a partir do certificado digital que assina o MDFe". O algoritmo é o do manual (o
mesmo RSA-SHA1 da assinatura XML de todos os DF-e), não escolha nossa.

A chave privada sai do cofre só pelo `material_para_assinatura()` e não é guardada em lugar nenhum.
"""

from __future__ import annotations

import base64

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.certificates.cofre import CertificadoA1


class ErroAssinaturaChave(ValueError):
    """Certificado sem chave RSA: o `sign` do manual não pode ser produzido."""


def assinar_chave(chave: str, certificado: CertificadoA1) -> str:
    """Base64 da assinatura RSA-SHA1 (PKCS#1 v1.5) dos 44 caracteres da chave."""
    chave_pem, _cadeia = certificado.material_para_assinatura()
    privada = serialization.load_pem_private_key(chave_pem.encode("ascii"), password=None)
    if not isinstance(privada, rsa.RSAPrivateKey):
        raise ErroAssinaturaChave("o sign do QR Code exige certificado com chave RSA")
    # RSA-SHA1 porque o manual o fixa (MOC MDF-e 3.00b §9.2.2; MOC CT-e 4.00 §9.2.2).
    assinatura = privada.sign(chave.encode("ascii"), padding.PKCS1v15(), hashes.SHA1())  # nosec B303
    return base64.b64encode(assinatura).decode("ascii")


__all__ = ["ErroAssinaturaChave", "assinar_chave"]
