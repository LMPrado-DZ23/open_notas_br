"""Raízes do sistema no contexto TLS: o que destrava SVRS e SEFAZ-SP.

Motivo medido (auditoria §28): com `ssl.create_default_context()` apenas, o handshake contra
`nfe-homologacao.svrs.rs.gov.br` falhava com `CERTIFICATE_VERIFY_FAILED — unable to get local
issuer certificate`. A cadeia sobe para raízes ICP-Brasil que não estão no bundle do OpenSSL.
"""

from __future__ import annotations

import ssl

from app.certificates.cofre import CertificadoA1, _carregar_raizes_do_sistema


class TestRaizesDoSistema:
    def test_ssl_context_do_certificado_continua_valido(self) -> None:
        from tests.test_fase2_certificado import SENHA, gerar_pfx

        cert = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
        ctx = cert.ssl_context()
        assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2

    def test_loja_real_do_sistema(self) -> None:
        """Contra a loja de verdade: no Windows carrega raízes; no Linux não há loja a importar.

        O laço sobre a loja (formato ignorado, raiz recusada) é exercitado com loja simulada em
        `tests/test_cofre_geradores_ramos.py`; aqui vale o que a plataforma em que roda oferece.
        """
        carregadas = _carregar_raizes_do_sistema(ssl.create_default_context())
        if hasattr(ssl, "enum_certificates"):
            assert carregadas > 0
        else:
            # `create_default_context` já usa a loja do sistema: a função é inerte.
            assert carregadas == 0
