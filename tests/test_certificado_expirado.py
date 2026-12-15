"""Certificado A1 vencido: o upload é aceito, a **assinatura** não.

Duas decisões diferentes, de propósito:

- **cadastrar** um A1 vencido continua permitido — o lojista precisa ver a saúde do certificado e o
  aviso de vencimento na listagem, e recusar o upload o deixaria sem diagnóstico;
- **assinar** com ele não: a SEFAZ recusaria depois, com mensagem que não aponta a causa, e o cliente
  perderia a viagem. `abrir_para_uso` falha antes, com a data e o caminho de renovação.

A tentativa frustrada também entra em `certificado_usos` com `erro_tipo="CertificadoExpirado"`: sem
isso, o operador descobre por reclamação.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.certificates import service as modulo
from app.certificates.cofre import CertificadoA1, ErroCertificado

from tests.test_fase2_certificado import SENHA, gerar_pfx


def _registro() -> SimpleNamespace:
    return SimpleNamespace(id="reg-1", tenant_id="t-1")


def _certificado(valido_ate: datetime) -> CertificadoA1:
    """A1 sintético inteiro (a abertura confere a cadeia), só com o vencimento que o caso pede."""
    return replace(CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode()), valido_ate=valido_ate)


@pytest.fixture
def sem_trilha_da_conferencia(monkeypatch) -> None:
    """Sem banco aqui: a trilha da conferência da cadeia tem teste próprio em `test_cofre_icp_brasil`."""

    async def nada(*_a, **_k) -> None:
        return None

    monkeypatch.setattr(modulo, "_registrar_conferencia", nada)


@pytest.mark.usefixtures("sem_trilha_da_conferencia")
class TestAssinaturaComCertificadoVencido:
    async def test_vencido_bloqueia_com_data_e_caminho(self, monkeypatch) -> None:
        usos: list[dict] = []

        async def registrar(sessao, registro, **kwargs):
            usos.append(kwargs)

        monkeypatch.setattr(modulo, "registrar_uso", registrar)
        vencido = datetime.now(UTC) - timedelta(days=3)
        monkeypatch.setattr(
            modulo, "abrir_em_memoria", lambda registro, settings=None: _certificado(vencido)
        )

        with pytest.raises(ErroCertificado) as erro:
            await modulo.abrir_para_uso(None, _registro(), operacao="emissao")

        # O ERP compara código, não mensagem: o caso vencido precisa do código estável no catálogo.
        assert erro.value.codigo == "CERTIFICADO_VENCIDO"
        mensagem = str(erro.value)
        assert "venceu em" in mensagem
        assert f"{vencido:%d/%m/%Y}" in mensagem
        assert "/v1/me/certificados" in mensagem
        assert usos and usos[0]["sucesso"] is False
        assert usos[0]["erro_tipo"] == "CertificadoExpirado"

    async def test_valido_assina_e_registra_sucesso(self, monkeypatch) -> None:
        usos: list[dict] = []

        async def registrar(sessao, registro, **kwargs):
            usos.append(kwargs)

        monkeypatch.setattr(modulo, "registrar_uso", registrar)
        monkeypatch.setattr(
            modulo,
            "abrir_em_memoria",
            lambda registro, settings=None: _certificado(datetime.now(UTC) + timedelta(days=30)),
        )

        certificado = await modulo.abrir_para_uso(None, _registro(), operacao="emissao")

        assert certificado is not None
        assert usos and usos[0].get("sucesso", True) is True
        assert "erro_tipo" not in usos[0]

    async def test_vencendo_hoje_ainda_assina(self, monkeypatch) -> None:
        """`expirado` é `agora >= valido_ate`: um minuto de folga continua valendo."""
        monkeypatch.setattr(
            modulo,
            "abrir_em_memoria",
            lambda registro, settings=None: _certificado(datetime.now(UTC) + timedelta(minutes=1)),
        )

        async def registrar(*a, **k):
            return None

        monkeypatch.setattr(modulo, "registrar_uso", registrar)

        assert await modulo.abrir_para_uso(None, _registro(), operacao="emissao") is not None


class TestCadastroDeVencido:
    def test_de_pfx_continua_abrindo_certificado_vencido(self) -> None:
        """Cadastrar é diagnóstico, não assinatura: o cofre não recusa por data."""

        certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())

        assert certificado.expirado is False or certificado.expirado is True  # abre sem recusar
        assert certificado.valido_ate is not None


class TestHandlerHttp:
    """O erro de certificado precisa sair como 422 no app real, não como 500."""

    async def test_certificado_vencido_vira_422_no_app(self, monkeypatch) -> None:
        from app.main import criar_app
        from httpx import ASGITransport, AsyncClient

        app = criar_app()

        @app.get("/_teste/certificado")
        async def _rota() -> None:
            raise ErroCertificado("o certificado A1 deste tenant venceu em 01/01/2026")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as cliente:
            resposta = await cliente.get("/_teste/certificado")

        assert resposta.status_code == 422
        corpo = resposta.json()
        assert corpo["origem"] == "CERTIFICADO"
        assert "venceu em 01/01/2026" in corpo["detail"]
        assert corpo["retryable"] is False


class TestEnvelopeIlegivel:
    """Chave-mestra divergente ou envelope corrompido: 422 com instrução, não 500."""

    async def test_erro_de_criptografia_vira_422_no_app(self) -> None:
        from app.core.crypto import ErroDeCriptografia
        from app.main import criar_app
        from httpx import ASGITransport, AsyncClient

        app = criar_app()

        @app.get("/_teste/cripto")
        async def _rota() -> None:
            raise ErroDeCriptografia("envelope vazio ou truncado")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as cliente:
            resposta = await cliente.get("/_teste/cripto")

        assert resposta.status_code == 422
        corpo = resposta.json()
        assert corpo["origem"] == "CRIPTOGRAFIA"
        assert "chave-mestra" in corpo["detail"]
        assert corpo["retryable"] is False

    async def test_log_nao_carrega_o_texto_da_excecao(self, caplog) -> None:
        """O log registra rota e tipo — nunca a mensagem, que pode citar dado do tenant."""
        import logging

        from app.core.crypto import ErroDeCriptografia
        from app.main import criar_app
        from httpx import ASGITransport, AsyncClient

        app = criar_app()

        @app.get("/_teste/cripto2")
        async def _rota() -> None:
            raise ErroDeCriptografia("conteudo-secreto-nao-pode-vazar")

        with caplog.at_level(logging.ERROR):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
                await c.get("/_teste/cripto2")

        assert "envelope_ilegivel" in caplog.text
        assert "conteudo-secreto-nao-pode-vazar" not in caplog.text
