"""Administração em produção pela identidade, com a chave estática fora do caminho (E9).

O que se prova (doc: `docs/SEGURANCA/admin-producao.md`):

- a aplicação **não sobe** em produção com `ADMIN_BOOTSTRAP_ABERTO=true` nem com `ADMIN_API_KEY`;
- se a configuração escapar do arranque, a requisição também recusa: em produção a `X-Admin-Key` não é lida e a flag
  de bootstrap não abre nada (404, como rota inexistente);
- o operador legítimo continua administrando: token de pessoa com `SUPER_ADMIN` habilita produção, cria e lista
  empresas; token de quem não é `SUPER_ADMIN` recebe 403; `ADMIN_HABILITADO=false` esconde as rotas até dele;
- fora de produção nada muda: a `X-Admin-Key` segue valendo (os demais testes de admin usam esse caminho).
"""

from __future__ import annotations

import base64
import uuid

import pytest
from app.api.admin_auth import exigir_admin_bootstrap
from app.core.config import Settings, get_settings, validar_ambiente_de_execucao
from fastapi import HTTPException

from tests.test_identidade_api import AUDIENCE, ISSUER, PUBLICA, _tenant, _vincular, token

CHAVE_MESTRA = base64.b64encode(b"k" * 32).decode()
CHAVE_ADMIN = "k" * 40


def _producao(**extra: object) -> Settings:
    base: dict[str, object] = {
        "_env_file": None,
        "environment": "production",
        "nfse_adapter": "sefin",
        "simulacao_fiscal_habilitada": False,
        "admin_bootstrap_aberto": False,
        "admin_api_key": None,
        "master_encryption_key": CHAVE_MESTRA,
    }
    base.update(extra)
    return Settings(**base)  # type: ignore[arg-type]


# ------------------------------------------------------------------------------------------------- arranque
def test_producao_sem_chave_estatica_nem_flag_sobe() -> None:
    validar_ambiente_de_execucao(_producao())


def test_producao_recusa_subir_com_bootstrap_aberto() -> None:
    with pytest.raises(ValueError, match="ADMIN_BOOTSTRAP_ABERTO"):
        validar_ambiente_de_execucao(_producao(admin_bootstrap_aberto=True))


def test_producao_recusa_subir_com_chave_estatica() -> None:
    with pytest.raises(ValueError, match="ADMIN_API_KEY"):
        validar_ambiente_de_execucao(_producao(admin_habilitado=True, admin_api_key=CHAVE_ADMIN))


def test_fora_de_producao_a_chave_e_a_flag_continuam_aceitas() -> None:
    validar_ambiente_de_execucao(
        Settings(
            _env_file=None,
            environment="development",
            admin_bootstrap_aberto=True,
            admin_habilitado=True,
            admin_api_key=CHAVE_ADMIN,
        )
    )


def test_flag_de_bootstrap_nao_abre_nada_em_producao() -> None:
    with pytest.raises(HTTPException) as erro:
        exigir_admin_bootstrap(x_admin_token=None, settings=_producao(admin_bootstrap_aberto=True))
    assert erro.value.status_code == 404


# ------------------------------------------------------------------------------------------------ requisição
@pytest.fixture
def producao(app_teste):
    """Produção com o provedor de identidade de teste e, de propósito, a chave estática e a flag escapando do
    arranque: a requisição tem de recusá-las sozinha."""
    estado = {
        "settings": _producao(
            admin_habilitado=True,
            admin_api_key=CHAVE_ADMIN,
            admin_bootstrap_aberto=True,
            oidc_issuer=ISSUER,
            oidc_audience=AUDIENCE,
            oidc_chave_publica=PUBLICA,
        )
    }
    app_teste.dependency_overrides[get_settings] = lambda: estado["settings"]
    yield estado
    app_teste.dependency_overrides.pop(get_settings, None)


async def _operador(sessao_db, tenant_pronto, papel: str) -> dict[str, str]:
    tenant = await _tenant(sessao_db, tenant_pronto)
    await _vincular(sessao_db, tenant, sujeito=f"operador-{papel}", papel=papel)
    return {"Authorization": f"Bearer {token(str(tenant.id), sujeito=f'operador-{papel}')}"}


async def test_chave_estatica_nao_e_lida_em_producao(cliente, tenant_pronto, producao) -> None:
    resposta = await cliente.put(
        f"/v1/admin/tenants/{tenant_pronto['tenant']['id']}/producao",
        json={"modelos": ["nfe"]},
        headers={"X-Admin-Key": CHAVE_ADMIN},
    )
    assert resposta.status_code == 404, resposta.text


async def test_super_admin_habilita_producao(cliente, sessao_db, tenant_pronto, producao) -> None:
    cabecalho = await _operador(sessao_db, tenant_pronto, "SUPER_ADMIN")
    alvo = tenant_pronto["tenant"]["id"]
    resposta = await cliente.put(
        f"/v1/admin/tenants/{alvo}/producao", json={"modelos": ["mdfe", "nfe"]}, headers=cabecalho
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["producao_modelos"] == ["mdfe", "nfe"]


async def test_quem_nao_e_super_admin_recebe_403(
    cliente, sessao_db, tenant_pronto, producao
) -> None:
    cabecalho = await _operador(sessao_db, tenant_pronto, "TENANT_ADMIN")
    resposta = await cliente.put(
        f"/v1/admin/tenants/{tenant_pronto['tenant']['id']}/producao",
        json={"modelos": ["nfe"]},
        headers=cabecalho,
    )
    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"


async def test_admin_desligado_esconde_a_rota_ate_do_super_admin(
    cliente, sessao_db, tenant_pronto, producao
) -> None:
    cabecalho = await _operador(sessao_db, tenant_pronto, "SUPER_ADMIN")
    producao["settings"] = producao["settings"].model_copy(update={"admin_habilitado": False})
    resposta = await cliente.post(
        f"/v1/admin/tenants/{tenant_pronto['tenant']['id']}/revogar-chave", headers=cabecalho
    )
    assert resposta.status_code == 404, resposta.text


async def test_bootstrap_aberto_nao_cria_empresa_em_producao(cliente, producao) -> None:
    resposta = await cliente.post("/v1/tenants", json={"slug": "sem-token", "nome": "Sem token"})
    assert resposta.status_code == 404, resposta.text


async def test_super_admin_cria_e_lista_empresas(
    cliente, sessao_db, tenant_pronto, producao
) -> None:
    cabecalho = await _operador(sessao_db, tenant_pronto, "SUPER_ADMIN")
    slug = f"pelo-rbac-{uuid.uuid4().hex[:8]}"
    criada = await cliente.post(
        "/v1/tenants", json={"slug": slug, "nome": "Pelo RBAC"}, headers=cabecalho
    )
    assert criada.status_code == 201, criada.text
    lista = await cliente.get("/v1/tenants", params={"limite": 200}, headers=cabecalho)
    assert lista.status_code == 200, lista.text
    assert slug in {item["slug"] for item in lista.json()["itens"]}


async def test_token_de_bootstrap_ainda_cria_a_primeira_empresa(cliente, producao) -> None:
    producao["settings"] = producao["settings"].model_copy(update={"admin_api_token": "t" * 32})
    resposta = await cliente.post(
        "/v1/tenants",
        json={"slug": f"primeira-{uuid.uuid4().hex[:8]}", "nome": "Primeira"},
        headers={"X-Admin-Token": "t" * 32},
    )
    assert resposta.status_code == 201, resposta.text
