"""Ramos do extrator de CNPJ do certificado e da escrita do arquivo privado.

O CNPJ do certificado A1 pode vir de dois lugares: do SAN (OID ICP-Brasil
2.16.76.1.3.3) ou do `subject` (CN/O). O extrator percorre o SAN inteiro — um
`OtherName` que não é de CNPJ, ou que é de CNPJ mas sem 14 dígitos, **não** pode
interromper a busca: há certificado ICP-Brasil com mais de um `OtherName`.

Regra de segurança fixada no segundo teste: arquivo privado que não pôde ser aberto
propaga o erro original (`OSError`), e não um erro do `finally`.

Certificados aqui são sintéticos, gerados no teste — nenhum PFX real.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.certificates.cofre import (
    OID_CNPJ,
    CertificadoA1,
    _escrever_privado,
)
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    pkcs12,
)
from cryptography.x509.oid import NameOID

from tests.icp_sintetica import der_texto as _der_utf8
from tests.test_fase2_certificado import CNPJ, SENHA, gerar_pfx

#: OID de outro dado de pessoa física/jurídica do SAN ICP-Brasil (não é CNPJ).
OID_OUTRO = x509.ObjectIdentifier("2.16.76.1.3.1")


def _pfx_com_san_misto() -> bytes:
    """PFX cujo SAN tem um `OtherName` de outro OID (com valor de 14 dígitos!) e o de CNPJ.

    `gerar_pfx()` emite só um `OtherName`, sempre com `OID_CNPJ`; para exercitar a
    varredura do SAN com mais de uma entrada a extensão é montada aqui com a mesma
    receita (chave RSA nova, autoassinado, validade curta). Continua sendo certificado
    de teste, descartável.
    """
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    # O subject não tem CNPJ de propósito: se o valor for encontrado, veio do SAN.
    nome = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "BR"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Empresa Teste LTDA"),
            x509.NameAttribute(NameOID.COMMON_NAME, "Empresa Teste LTDA"),
        ]
    )
    agora = datetime.now(UTC)
    construtor = (
        x509.CertificateBuilder()
        .subject_name(nome)
        .issuer_name(nome)
        .public_key(chave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(agora - timedelta(days=1))
        .not_valid_after(agora + timedelta(days=365))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    # Mesmo comprimento de um CNPJ: um extrator que ignorasse o OID
                    # devolveria este valor.
                    x509.OtherName(OID_OUTRO, _der_utf8("99999999000199")),
                    x509.OtherName(OID_CNPJ, _der_utf8(CNPJ)),
                ]
            ),
            critical=False,
        )
    )
    certificado = construtor.sign(chave, hashes.SHA256())
    return pkcs12.serialize_key_and_certificates(
        name=b"teste",
        key=chave,
        cert=certificado,
        cas=None,
        encryption_algorithm=BestAvailableEncryption(SENHA),
    )


class TestCnpjDoCertificado:
    def test_san_com_outro_oid_e_pulado_ate_o_cnpj(self) -> None:
        """O `OtherName` de outro OID é ignorado mesmo com 14 dígitos; o CNPJ vem do OID
        correto, e não do `subject` (que aqui não tem CNPJ)."""
        certificado = CertificadoA1.de_pfx(_pfx_com_san_misto(), SENHA.decode())

        assert certificado.cnpj == CNPJ

    def test_san_com_cnpj_sem_14_digitos_nao_vira_cnpj(self) -> None:
        """CNPJ do SAN que não tem 14 dígitos é recusado: o certificado fica sem CNPJ em vez
        de aceitar um identificador truncado."""
        certificado = CertificadoA1.de_pfx(gerar_pfx(cnpj="123"), SENHA.decode())

        assert certificado.cnpj is None


class TestEscritaPrivada:
    def test_falha_de_abertura_propaga_o_erro_original(self, tmp_path) -> None:
        """Diretório inexistente: o `FileNotFoundError` sobe como está — o `finally` não
        tenta fechar um descritor que nunca existiu."""
        alvo = tmp_path / "nao_existe" / "chave.pem"

        with pytest.raises(FileNotFoundError):
            _escrever_privado(alvo, b"conteudo")

        assert not alvo.exists()
