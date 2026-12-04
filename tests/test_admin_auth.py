"""Autenticação administrativa: substituição da ADR-0001 (token estático e porta aberta em dev).

O que se prova, em ordem de importância:

- **sem token e sem flag, a rota não existe (404)** — em qualquer ambiente. Era isso que a ADR-0001 deixava passar
  em desenvolvimento, com um aviso em log que ninguém lê;
- **token configurado manda**: com `ADMIN_API_TOKEN` definido, a flag de desenvolvimento **não** abre a porta
  (senão um ambiente com token ficaria aberto por uma flag esquecida);
- **chave de admin** (`X-Admin-Key`) é caminho separado, com 404 quando desligada e 401 quando errada;
- **flag explícita** (`ADMIN_BOOTSTRAP_ABERTO=true`) abre, e o log registra o caminho usado — auditoria de quem
  entrou, não só de que entrou.
"""

from __future__ import annotations

import pytest
from app.api.admin_auth import (
    CAMINHO_CHAVE_ADMIN,
    exigir_admin_bootstrap,
    exigir_chave_admin,
)
from app.core.config import Settings
from fastapi import HTTPException


def settings(**extra: object) -> Settings:
    base: dict[str, object] = {"admin_api_token": "", "admin_bootstrap_aberto": False}
    base.update(extra)
    return Settings(**base)  # type: ignore[arg-type]


class TestBootstrap:
    def test_sem_token_e_sem_flag_e_404(self) -> None:
        """Em qualquer ambiente. Antes, fora de produção, a porta ficava aberta."""
        with pytest.raises(HTTPException) as erro:
            exigir_admin_bootstrap(x_admin_token=None, settings=settings())
        assert erro.value.status_code == 404

    def test_token_certo_passa(self) -> None:
        exigir_admin_bootstrap(x_admin_token="t" * 32, settings=settings(admin_api_token="t" * 32))

    def test_token_errado_e_403(self) -> None:
        with pytest.raises(HTTPException) as erro:
            exigir_admin_bootstrap(
                x_admin_token="errado", settings=settings(admin_api_token="certo")
            )
        assert erro.value.status_code == 403

    def test_sem_token_informado_e_403_quando_ha_token_configurado(self) -> None:
        with pytest.raises(HTTPException) as erro:
            exigir_admin_bootstrap(x_admin_token=None, settings=settings(admin_api_token="certo"))
        assert erro.value.status_code == 403

    def test_flag_abre_quando_nao_ha_token(self) -> None:
        exigir_admin_bootstrap(x_admin_token=None, settings=settings(admin_bootstrap_aberto=True))

    def test_token_manda_sobre_a_flag(self) -> None:
        """Ambiente com token configurado não fica aberto por flag esquecida."""
        cfg = settings(admin_api_token="certo", admin_bootstrap_aberto=True)
        with pytest.raises(HTTPException) as erro:
            exigir_admin_bootstrap(x_admin_token=None, settings=cfg)
        assert erro.value.status_code == 403
        exigir_admin_bootstrap(x_admin_token="certo", settings=cfg)

    def test_flag_emite_aviso_no_log(self, caplog) -> None:
        import logging

        with caplog.at_level(logging.WARNING):
            exigir_admin_bootstrap(
                x_admin_token=None, settings=settings(admin_bootstrap_aberto=True)
            )
        assert "bootstrap_aberto_por_flag" in caplog.text


class TestChaveAdmin:
    def test_desligado_e_404(self) -> None:
        with pytest.raises(HTTPException) as erro:
            exigir_chave_admin(x_admin_key="x", settings=settings())
        assert erro.value.status_code == 404

    def test_sem_chave_configurada_e_404_mesmo_habilitado(self) -> None:
        with pytest.raises(HTTPException) as erro:
            exigir_chave_admin(x_admin_key="x", settings=settings(admin_habilitado=True))
        assert erro.value.status_code == 404

    def test_chave_certa_passa(self) -> None:
        cfg = settings(admin_habilitado=True, admin_api_key="k" * 40)
        exigir_chave_admin(x_admin_key="k" * 40, settings=cfg)

    def test_chave_errada_e_401(self) -> None:
        cfg = settings(admin_habilitado=True, admin_api_key="k" * 40)
        with pytest.raises(HTTPException) as erro:
            exigir_chave_admin(x_admin_key="outra", settings=cfg)
        assert erro.value.status_code == 401

    def test_sem_chave_enviada_e_401(self) -> None:
        cfg = settings(admin_habilitado=True, admin_api_key="k" * 40)
        with pytest.raises(HTTPException) as erro:
            exigir_chave_admin(x_admin_key=None, settings=cfg)
        assert erro.value.status_code == 401

    def test_log_registra_o_caminho(self, caplog) -> None:
        import logging

        cfg = settings(admin_habilitado=True, admin_api_key="k" * 40)
        with caplog.at_level(logging.INFO):
            exigir_chave_admin(x_admin_key="k" * 40, settings=cfg)
        assert CAMINHO_CHAVE_ADMIN in caplog.text


class TestBootstrapNaRota:
    async def test_rota_recusa_quando_flag_desligada(self, cliente, app_teste) -> None:
        """A rota real, com a configuração de produção: 404, não criação de empresa."""
        from app.api import deps

        app_teste.dependency_overrides[deps.get_settings] = lambda: settings()
        try:
            resposta = await cliente.post(
                "/v1/tenants", json={"slug": "sem-bootstrap", "nome": "Sem Bootstrap"}
            )
        finally:
            app_teste.dependency_overrides.pop(deps.get_settings, None)
        assert resposta.status_code == 404

    async def test_rota_aceita_com_flag_ligada(self, cliente) -> None:
        """No ambiente de teste a flag está ligada (conftest): o caminho normal continua funcionando."""
        resposta = await cliente.post(
            "/v1/tenants", json={"slug": "com-bootstrap", "nome": "Com Bootstrap"}
        )
        assert resposta.status_code in (200, 201), resposta.text
