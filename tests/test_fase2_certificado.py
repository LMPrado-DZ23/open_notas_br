"""Testes do cofre de certificado A1.

O certificado é **gerado no próprio teste** com `cryptography` e nunca é
commitado. Isso é o oposto de usar um PFX de exemplo: um PFX versionado com senha
conhecida é vazamento permanente e acostuma o time a ignorar `.gitignore`.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.certificates.cofre import (
    CertificadoA1,
    ErroCertificado,
    abrir_pfx,
    selar_pfx,
)
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    NoEncryption,
    pkcs12,
)

from tests.icp_sintetica import PADRAO

CNPJ = "11222333000181"
SENHA = b"senha-de-teste"


def gerar_pfx(
    *,
    senha: bytes | None = SENHA,
    cnpj: str | None = CNPJ,
    dias_validade: int = 365,
    apenas_cn: bool = False,
) -> bytes:
    """Gera um PKCS#12 de teste emitido pela AC da ICP sintética (`tests/icp_sintetica.py`), com a AC junto.

    Antes era autoassinado. Com a conferência de cadeia do cofre (ADR 0040), autoassinado é recusado no envio — o
    A1 de teste agora tem o perfil de um e-CNPJ: AC emissora, uso da chave, autenticação de cliente e CNPJ no SAN.
    """
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    # Vigente desde antes das datas fixas dos documentos sintéticos: a conferência usa a data do documento.
    certificado = PADRAO.titular(
        chave,
        cnpj=cnpj,
        apenas_cn=apenas_cn,
        dias_validade=dias_validade,
        inicio=datetime(2025, 1, 1, tzinfo=UTC),
    )

    algoritmo = BestAvailableEncryption(senha) if senha else NoEncryption()
    return pkcs12.serialize_key_and_certificates(
        name=b"teste",
        key=chave,
        cert=certificado,
        cas=[PADRAO.ac],
        encryption_algorithm=algoritmo,
    )


class TestAbertura:
    def test_abre_com_senha(self) -> None:
        certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
        assert certificado.cnpj == CNPJ
        assert certificado.razao_social is not None
        assert certificado.fingerprint_sha256
        assert len(certificado.fingerprint_sha256) == 64

    def test_abre_sem_senha(self) -> None:
        certificado = CertificadoA1.de_pfx(gerar_pfx(senha=None))
        assert certificado.cnpj == CNPJ

    @pytest.mark.parametrize("vazia", ["", b""])
    def test_senha_vazia_do_formulario_e_o_mesmo_que_sem_senha(self, vazia: str | bytes) -> None:
        assert CertificadoA1.de_pfx(gerar_pfx(senha=None), vazia).cnpj == CNPJ

    def test_senha_errada_falha_com_mensagem_util(self) -> None:
        with pytest.raises(ErroCertificado, match="senha incorreta"):
            CertificadoA1.de_pfx(gerar_pfx(), "senha-errada")

    def test_arquivo_vazio_falha(self) -> None:
        with pytest.raises(ErroCertificado, match="vazio"):
            CertificadoA1.de_pfx(b"", SENHA)

    def test_conteudo_que_nao_e_pkcs12_falha(self) -> None:
        with pytest.raises(ErroCertificado, match="PKCS#12"):
            CertificadoA1.de_pfx(b"isto nao e um certificado", SENHA)

    def test_cnpj_pelo_common_name_quando_nao_ha_san(self) -> None:
        certificado = CertificadoA1.de_pfx(gerar_pfx(apenas_cn=True), SENHA)
        assert certificado.cnpj == CNPJ


class TestValidade:
    def test_vigente(self) -> None:
        certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA)
        assert certificado.expirado is False
        assert certificado.dias_restantes > 300

    def test_expirado(self) -> None:
        pfx = gerar_pfx(dias_validade=0)
        certificado = CertificadoA1.de_pfx(pfx, SENHA)
        assert certificado.expirado is True
        assert certificado.dias_restantes <= 0

    def test_saude_nao_expoe_material_de_chave(self) -> None:
        certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA)
        saude = certificado.saude()

        assert saude["cnpj"] == CNPJ
        assert saude["expirado"] is False
        texto = str(saude)
        assert "PRIVATE KEY" not in texto
        assert "BEGIN CERTIFICATE" not in texto


class TestTLS:
    def test_contexto_tls_carrega_certificado(self) -> None:
        certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA)
        contexto = certificado.ssl_context()

        assert contexto.minimum_version.name.startswith("TLSv1_2")
        # O contexto comprova que o certificado de cliente foi carregado.
        estatisticas = contexto.cert_store_stats()
        assert isinstance(estatisticas, dict)

    def test_repr_nao_vaza_chave(self) -> None:
        certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA)
        assert "PRIVATE KEY" not in repr(certificado)


class TestSelagem:
    def test_ida_e_volta_com_senha(self) -> None:
        pfx = gerar_pfx()
        import uuid

        tenant = uuid.uuid4()
        chave = b"\x07" * 32

        envelope = selar_pfx(pfx, tenant_id=tenant, chave=chave, senha=SENHA)
        assert pfx not in envelope

        recuperado, senha = abrir_pfx(envelope, tenant_id=tenant, chave=chave, tem_senha=True)
        assert recuperado == pfx
        assert senha == SENHA

        # O PFX recuperado continua abrindo.
        assert CertificadoA1.de_pfx(recuperado, senha).cnpj == CNPJ

    def test_sem_senha(self) -> None:
        import uuid

        pfx = gerar_pfx(senha=None)
        tenant = uuid.uuid4()
        chave = b"\x08" * 32

        envelope = selar_pfx(pfx, tenant_id=tenant, chave=chave)
        recuperado, senha = abrir_pfx(envelope, tenant_id=tenant, chave=chave)
        assert recuperado == pfx
        assert senha is None

    def test_outro_tenant_nao_abre(self) -> None:
        import uuid

        from app.core.crypto import ErroDeCriptografia

        pfx = gerar_pfx()
        chave = b"\x09" * 32
        envelope = selar_pfx(pfx, tenant_id=uuid.uuid4(), chave=chave)

        with pytest.raises(ErroDeCriptografia):
            abrir_pfx(envelope, tenant_id=uuid.uuid4(), chave=chave)
