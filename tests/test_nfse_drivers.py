"""Contrato do resultado normalizado dos drivers de NFS-e."""

from __future__ import annotations


class TestContrato:
    def test_resultado_normalizado_tem_os_campos(self) -> None:
        from app.nfse.drivers import CategoriaErro, ResultadoDriver

        ok = ResultadoDriver(sucesso=True, protocolo="123", numero_nfse="456")
        assert ok.protocolo == "123"
        assert ok.erro_categoria is None

        falha = ResultadoDriver(sucesso=False, codigo="E10", erro_categoria=CategoriaErro.MUNICIPIO)
        assert falha.erro_categoria is CategoriaErro.MUNICIPIO

    def test_categoria_espelha_rfc7807(self) -> None:
        from app.core.errors import OrigemErro
        from app.nfse.drivers import CategoriaErro

        for nome in ("SEFAZ", "MUNICIPIO", "VALIDACAO", "INTERNO"):
            assert CategoriaErro(nome) is not None
            assert OrigemErro(nome) is not None
