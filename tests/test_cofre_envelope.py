"""Cofre do certificado: envelope selado, recusas e extração de CNPJ.

O `abrir_pfx` desmonta um envelope montado por `selar_pfx`. Ele precisa recusar — e não estourar — três
corrupções possíveis: corpo curto demais, tamanho declarado maior que o corpo e tamanho zero. Cada uma
é um caminho de erro real de backup/restauração mal feita.
"""

from __future__ import annotations

import uuid

import pytest
from app.certificates.cofre import (
    CertificadoA1,
    ErroCertificado,
    abrir_pfx,
    selar_pfx,
)

CHAVE = b"k" * 32  # Cofre espera 32 bytes crus (AES-256), não base64
TENANT = uuid.uuid4()
PFX = b"\x30\x82simulado"


class TestEnvelope:
    def test_ida_e_volta_sem_senha(self) -> None:
        envelope = selar_pfx(PFX, tenant_id=TENANT, chave=CHAVE)

        pfx, senha = abrir_pfx(envelope, tenant_id=TENANT, chave=CHAVE)

        assert pfx == PFX
        assert senha is None

    def test_ida_e_volta_com_senha(self) -> None:
        envelope = selar_pfx(PFX, tenant_id=TENANT, chave=CHAVE, senha=b"segredo")

        pfx, senha = abrir_pfx(envelope, tenant_id=TENANT, chave=CHAVE, tem_senha=True)

        assert pfx == PFX
        assert senha == b"segredo"

    def test_envelope_de_outro_tenant_nao_abre(self) -> None:
        envelope = selar_pfx(PFX, tenant_id=TENANT, chave=CHAVE)

        from app.core.crypto import ErroDeCriptografia

        with pytest.raises(ErroDeCriptografia):
            abrir_pfx(envelope, tenant_id=uuid.uuid4(), chave=CHAVE)

    def test_envelope_truncado_recusa(self, monkeypatch) -> None:
        """Corpo com menos de 4 bytes não tem cabeçalho de tamanho."""
        envelope = selar_pfx(b"", tenant_id=TENANT, chave=CHAVE)

        with pytest.raises(ErroCertificado) as erro:
            abrir_pfx(envelope, tenant_id=TENANT, chave=CHAVE)

        assert "truncado" in str(erro.value) or "inconsistente" in str(erro.value)

    def test_tamanho_declarado_maior_que_o_corpo_recusa(self) -> None:
        from app.core.crypto import Cofre, aad_do_tenant

        # Cabeçalho diz 999 bytes, mas o corpo não tem isso.
        corpo = (999).to_bytes(4, "big") + b"curto"
        envelope = Cofre(CHAVE).selar(corpo, aad=aad_do_tenant(TENANT))

        with pytest.raises(ErroCertificado) as erro:
            abrir_pfx(envelope, tenant_id=TENANT, chave=CHAVE)

        assert "inconsistente" in str(erro.value)

    def test_tamanho_zero_recusa(self) -> None:
        from app.core.crypto import Cofre, aad_do_tenant

        corpo = (0).to_bytes(4, "big") + b"resto"
        envelope = Cofre(CHAVE).selar(corpo, aad=aad_do_tenant(TENANT))

        with pytest.raises(ErroCertificado) as erro:
            abrir_pfx(envelope, tenant_id=TENANT, chave=CHAVE)

        assert "inconsistente" in str(erro.value)


class TestDePfx:
    def test_pfx_vazio_recusa(self) -> None:
        with pytest.raises(ErroCertificado) as erro:
            CertificadoA1.de_pfx(b"")

        assert "vazio" in str(erro.value)

    def test_conteudo_que_nao_e_pkcs12_recusa(self) -> None:
        with pytest.raises(ErroCertificado) as erro:
            CertificadoA1.de_pfx(b"nao-e-um-pfx", "senha")

        assert "senha incorreta" in str(erro.value)

    def test_pfx_real_sem_senha_abre(self) -> None:
        """Mesmo caminho da emissão: PFX gerado no teste, aberto pelo cofre."""
        from tests.test_fase2_certificado import SENHA, gerar_pfx

        certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())

        assert certificado.cnpj == "11222333000181"
        assert certificado.valido_ate is not None
        chave_pem, _cadeia = certificado.material_para_assinatura()
        assert str(chave_pem).startswith("-----BEGIN")


class TestBordasDoEnvelope:
    @staticmethod
    def _selar(corpo: bytes) -> bytes:
        from app.core.crypto import Cofre, aad_do_tenant

        return Cofre(CHAVE).selar(corpo, aad=aad_do_tenant(TENANT))

    def test_senha_guardada_so_sai_para_quem_declara_que_ela_existe(self) -> None:
        """A linha do banco diz `tem_senha`; com ela falsa, sobra no envelope não vira senha nem é devolvida."""
        envelope = selar_pfx(PFX, tenant_id=TENANT, chave=CHAVE, senha=b"segredo")
        assert abrir_pfx(envelope, tenant_id=TENANT, chave=CHAVE) == (PFX, None)

    @pytest.mark.parametrize(
        ("corpo", "motivo"), [(b"\x00\x00\x01", "truncado"), (b"\x00\x00\x00\x00", "inconsistente")]
    )
    def test_cabecalho_de_quatro_bytes(self, corpo: bytes, motivo: str) -> None:
        with pytest.raises(ErroCertificado, match=motivo):
            abrir_pfx(self._selar(corpo), tenant_id=TENANT, chave=CHAVE)

    def test_menor_tamanho_declarado_e_um_byte(self) -> None:
        envelope = self._selar(b"\x00\x00\x00\x01x")
        assert abrir_pfx(envelope, tenant_id=TENANT, chave=CHAVE) == (b"x", None)


def test_chave_em_disco_fica_so_para_o_dono(monkeypatch) -> None:
    """O handshake mTLS passa a chave por arquivo: pasta 0700 e arquivo 0600, antes de gravar o conteúdo."""
    from pathlib import Path

    from app.certificates import cofre

    modos: list[tuple[str, int, int]] = []
    original = Path.chmod

    def chmod(caminho: Path, modo: int, **extra: object) -> None:
        tamanho = caminho.stat().st_size if caminho.is_file() else 0
        modos.append((caminho.name if caminho.is_file() else "pasta", modo, tamanho))
        original(caminho, modo)

    monkeypatch.setattr(Path, "chmod", chmod)
    with cofre._diretorio_privado() as pasta:
        cofre._escrever_privado(pasta / "key.pem", b"chave")
        assert (pasta / "key.pem").read_bytes() == b"chave"
    assert modos[:2] == [("pasta", 0o700, 0), ("key.pem", 0o600, 0)]


def test_cnpj_fora_do_perfil_so_vem_do_campo_da_icp_brasil() -> None:
    """Titular que não passa na conferência ainda mostra o CNPJ do SAN, mas só do OID do e-CNPJ."""
    from app.certificates.cofre import _extrair_cnpj
    from cryptography.x509 import ObjectIdentifier

    from tests.icp_sintetica import PADRAO, chave_rsa, der_texto

    chave = chave_rsa()
    valor = der_texto("11222333000180")  # dígito errado: o titular não é reconhecido
    no_campo = PADRAO.titular(chave, cnpj=None, san_valor=valor)
    em_outro = PADRAO.titular(
        chave, cnpj=None, san_valor=valor, san_oid=ObjectIdentifier("2.16.76.1.3.1")
    )
    curto = PADRAO.titular(chave, cnpj=None, san_valor=der_texto("112223330001"))
    assert _extrair_cnpj(no_campo) == "11222333000180"
    assert _extrair_cnpj(em_outro) is None
    assert _extrair_cnpj(curto) is None
