"""ICP sintética de teste: raiz, AC e titular com o perfil que a conferência do cofre exige (ADR 0040).

Fica fora dos módulos de teste porque o `conftest` e vários testes usam: a raiz entra no ambiente
(`CERTIFICADO_RAIZES_SINTETICAS_PEM`) antes de a aplicação ler a configuração, e todo A1 de teste (`gerar_pfx`) é
emitido pela AC daqui. Nada é lido do disco nem da rede; as chaves nascem no processo.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from functools import cached_property

from app.certificates.cofre import OID_CNPJ
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

Chave = rsa.RSAPrivateKey


def chave_rsa() -> Chave:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def nome(cn: str, organizacao: str = "ICP Sintetica de Teste") -> x509.Name:
    return x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "BR"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, organizacao),
            x509.NameAttribute(NameOID.COMMON_NAME, cn),
        ]
    )


def der_texto(texto: str, tag: int = 0x0C) -> bytes:
    """Valor de `otherName` como o SAN ICP-Brasil carrega: tag de texto + tamanho curto + bytes."""
    bruto = texto.encode("utf-8")
    assert len(bruto) < 128
    return bytes([tag, len(bruto)]) + bruto


def uso_de_ac() -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=False,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=True,
        crl_sign=True,
        encipher_only=False,
        decipher_only=False,
    )


def uso_de_titular(*, assinatura: bool = True) -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=assinatura,
        content_commitment=True,
        key_encipherment=True,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=False,
        crl_sign=False,
        encipher_only=False,
        decipher_only=False,
    )


def certificado_de_ac(
    *,
    sujeito: x509.Name,
    chave: Chave,
    emissor: x509.Name | None = None,
    chave_emissor: Chave | None = None,
    inicio: datetime | None = None,
    fim: datetime | None = None,
    basicas: x509.BasicConstraints | None = None,
    uso: x509.KeyUsage | None = None,
    lcr: Sequence[str] = (),
) -> x509.Certificate:
    """AC (raiz quando `emissor` é `None`). Cada parâmetro existe para um teste quebrar um elo de propósito."""
    agora = datetime.now(UTC)
    construtor = (
        x509.CertificateBuilder()
        .subject_name(sujeito)
        .issuer_name(emissor or sujeito)
        .public_key(chave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(inicio or agora - timedelta(days=30))
        .not_valid_after(fim or agora + timedelta(days=3650))
    )
    if basicas is not None:
        construtor = construtor.add_extension(basicas, critical=True)
    if uso is not None:
        construtor = construtor.add_extension(uso, critical=True)
    if lcr:
        construtor = construtor.add_extension(pontos_de_lcr(lcr), critical=False)
    return construtor.sign(chave_emissor or chave, hashes.SHA256())


def pontos_de_lcr(urls: Sequence[str]) -> x509.CRLDistributionPoints:
    return x509.CRLDistributionPoints(
        [
            x509.DistributionPoint(
                full_name=[x509.UniformResourceIdentifier(url)],
                relative_name=None,
                reasons=None,
                crl_issuer=None,
            )
            for url in urls
        ]
    )


class IcpSintetica:
    """Raiz → AC → titulares. Chaves geradas uma vez por instância."""

    def __init__(self, rotulo: str = "Teste") -> None:
        self.rotulo = rotulo

    @cached_property
    def chave_raiz(self) -> Chave:
        return chave_rsa()

    @cached_property
    def chave_ac(self) -> Chave:
        return chave_rsa()

    @cached_property
    def nome_raiz(self) -> x509.Name:
        return nome(f"Raiz Sintetica {self.rotulo}")

    @cached_property
    def nome_ac(self) -> x509.Name:
        return nome(f"AC Sintetica {self.rotulo}")

    @cached_property
    def raiz(self) -> x509.Certificate:
        return certificado_de_ac(
            sujeito=self.nome_raiz,
            chave=self.chave_raiz,
            basicas=x509.BasicConstraints(ca=True, path_length=1),
            uso=uso_de_ac(),
        )

    @cached_property
    def ac(self) -> x509.Certificate:
        return certificado_de_ac(
            sujeito=self.nome_ac,
            chave=self.chave_ac,
            emissor=self.nome_raiz,
            chave_emissor=self.chave_raiz,
            basicas=x509.BasicConstraints(ca=True, path_length=0),
            uso=uso_de_ac(),
        )

    @property
    def raiz_pem(self) -> str:
        return self.raiz.public_bytes(Encoding.PEM).decode("ascii")

    def titular(
        self,
        chave: Chave,
        *,
        cnpj: str | None = "11222333000181",
        apenas_cn: bool = False,
        dias_validade: int = 365,
        inicio: datetime | None = None,
        uso: x509.KeyUsage | None = None,
        sem_uso: bool = False,
        estendido: Sequence[x509.ObjectIdentifier] | None = (
            ExtendedKeyUsageOID.CLIENT_AUTH,
            ExtendedKeyUsageOID.EMAIL_PROTECTION,
        ),
        basicas: x509.BasicConstraints | None = None,
        san_valor: bytes | None = None,
        san_oid: x509.ObjectIdentifier = OID_CNPJ,
        serial_dn: str | None = None,
        lcr: Sequence[str] = (),
        emissor: x509.Name | None = None,
        chave_emissor: Chave | None = None,
        serial: int | None = None,
    ) -> x509.Certificate:
        agora = datetime.now(UTC)
        cn = f"Empresa Teste LTDA:{cnpj}" if cnpj else "Empresa Teste LTDA"
        construtor = (
            x509.CertificateBuilder()
            .subject_name(
                x509.Name(
                    [
                        *nome(cn, "Empresa Teste LTDA"),
                        *(
                            [x509.NameAttribute(NameOID.SERIAL_NUMBER, serial_dn)]
                            if serial_dn
                            else []
                        ),
                    ]
                )
            )
            .issuer_name(emissor or self.nome_ac)
            .public_key(chave.public_key())
            .serial_number(serial or x509.random_serial_number())
            .not_valid_before(inicio or agora - timedelta(days=1))
            .not_valid_after(agora + timedelta(days=dias_validade))
            .add_extension(
                basicas or x509.BasicConstraints(ca=False, path_length=None), critical=True
            )
        )
        if not sem_uso:
            construtor = construtor.add_extension(uso or uso_de_titular(), critical=True)
        if estendido is not None:
            construtor = construtor.add_extension(
                x509.ExtendedKeyUsage(list(estendido)), critical=False
            )
        if san_valor is not None or (cnpj and not apenas_cn):
            valor = san_valor if san_valor is not None else der_texto(cnpj or "")
            construtor = construtor.add_extension(
                x509.SubjectAlternativeName([x509.OtherName(san_oid, valor)]), critical=False
            )
        if lcr:
            construtor = construtor.add_extension(pontos_de_lcr(lcr), critical=False)
        return construtor.sign(chave_emissor or self.chave_ac, hashes.SHA256())

    def lcr(
        self,
        revogados: Sequence[int] = (),
        *,
        emissor: x509.Name | None = None,
        chave: Chave | None = None,
        ultima: datetime | None = None,
        proxima: datetime | None = None,
        extensoes: Sequence[tuple[x509.ExtensionType, bool]] = (),
    ) -> x509.CertificateRevocationList:
        """LCR da AC (ou do `emissor`/`chave` dados), com os seriais revogados."""
        agora = datetime.now(UTC)
        construtor = (
            x509.CertificateRevocationListBuilder()
            .issuer_name(emissor or self.nome_ac)
            .last_update(ultima or agora - timedelta(hours=1))
            .next_update(proxima or agora + timedelta(days=1))
        )
        for extensao, critica in extensoes:
            construtor = construtor.add_extension(extensao, critical=critica)
        for serial in revogados:
            construtor = construtor.add_revoked_certificate(
                x509.RevokedCertificateBuilder()
                .serial_number(serial)
                .revocation_date(agora - timedelta(hours=2))
                .build()
            )
        return construtor.sign(chave or self.chave_ac, hashes.SHA256())


#: A ICP sintética da suíte: a raiz dela é a que o `conftest` põe no ambiente.
PADRAO = IcpSintetica()

__all__ = ["PADRAO", "IcpSintetica", "certificado_de_ac", "chave_rsa", "der_texto", "nome"]


#: e-CPF de teste (DOC-ICP-04, OID 2.16.76.1.3.1): nascimento ddmmaaaa + CPF + NIS + RG + órgão/UF. Os valores além
#: do CPF são marcadores reconhecíveis, para o teste provar que não vazam.
NASCIMENTO = "07041983"
CPF = "52998224725"
NIS = "17033259504"
RG = "MG9876543210123"
ORGAO = "SSPMG     "


def campo_pf(cpf: str = CPF) -> bytes:
    return der_texto(NASCIMENTO + cpf + NIS + RG + ORGAO, 0x04)
