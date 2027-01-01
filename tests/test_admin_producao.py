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
        # A suíte roda com a raiz sintética do cofre, que produção também recusa.
        "certificado_raizes_sinteticas_pem": "",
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


async def _operador(sessao_db, tenant_pronto, papel: str, *, mfa: bool = True) -> dict[str, str]:
    """Pessoa com `papel` na empresa de `tenant_pronto`; por padrão com MFA de agora no token."""
    tenant = await _tenant(sessao_db, tenant_pronto)
    sujeito = f"operador-{papel}"
    await _vincular(sessao_db, tenant, sujeito=sujeito, papel=papel)
    return {"Authorization": f"Bearer {token(str(tenant.id), sujeito=sujeito, mfa=mfa)}"}


def _rotas_de_plataforma() -> list[tuple[str, str]]:
    """Inventário pelo roteador: toda rota cuja dependência é um portão de plataforma."""
    from app.api.admin_operador import (
        exigir_bootstrap_ou_operador,
        exigir_operador_da_plataforma,
        exigir_operador_ou_servico,
        exigir_super_admin,
    )

    from tests.test_transporte_inventario import _dependencias, _rotas_do_app

    portoes = {
        exigir_operador_da_plataforma,
        exigir_bootstrap_ou_operador,
        exigir_operador_ou_servico,
        exigir_super_admin,
    }
    rotas = []
    for rota in _rotas_do_app():
        if portoes & set(_dependencias(rota.dependant)):
            for metodo in sorted(rota.methods):
                rotas.append((metodo, rota.path))
    return rotas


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


async def test_tenant_admin_nao_habilita_o_proprio_modelo(
    cliente, sessao_db, tenant_pronto, producao
) -> None:
    """O alvo é a própria empresa do `TENANT_ADMIN`: administrar a empresa não inclui ligar a produção."""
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


async def test_tenant_admin_nao_lista_empresas(cliente, sessao_db, tenant_pronto, producao) -> None:
    cabecalho = await _operador(sessao_db, tenant_pronto, "TENANT_ADMIN")
    resposta = await cliente.get("/v1/tenants", headers=cabecalho)
    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"


async def test_token_de_bootstrap_nao_abre_rota_de_plataforma(
    cliente, tenant_pronto, producao
) -> None:
    producao["settings"] = producao["settings"].model_copy(update={"admin_api_token": "t" * 32})
    resposta = await cliente.put(
        f"/v1/admin/tenants/{tenant_pronto['tenant']['id']}/producao",
        json={"modelos": ["nfe"]},
        headers={"X-Admin-Token": "t" * 32},
    )
    assert resposta.status_code == 404, resposta.text


def test_inventario_de_rotas_de_plataforma_nao_esta_vazio() -> None:
    rotas = set(_rotas_de_plataforma())
    assert ("PUT", "/admin/tenants/{tenant_id}/producao") in rotas
    assert ("POST", "/tenants") in rotas and ("GET", "/tenants") in rotas
    assert ("POST", "/admin/dlq/{item_id}/replay") in rotas


async def test_admin_desligado_esconde_toda_rota_de_plataforma(
    cliente, sessao_db, tenant_pronto, producao
) -> None:
    """Por inventário: com `ADMIN_HABILITADO=false`, o `SUPER_ADMIN` com MFA recebe 404 em todas, inclusive
    `/v1/tenants` (o caminho do token de identidade não ignora a chave)."""
    import re

    cabecalho = await _operador(sessao_db, tenant_pronto, "SUPER_ADMIN")
    producao["settings"] = producao["settings"].model_copy(update={"admin_habilitado": False})
    respostas = {}
    for metodo, molde in _rotas_de_plataforma():
        caminho = "/v1" + re.sub(r"\{[^}]+\}", str(uuid.uuid4()), molde)
        resposta = await cliente.request(metodo, caminho, json={}, headers=cabecalho)
        respostas[f"{metodo} {molde}"] = resposta.status_code
    assert set(respostas.values()) == {404}, respostas


# ------------------------------------------------------------------------------------------------------- MFA
def _token_com_mfa_de(tenant_id: str, sujeito: str, minutos_atras: int, **evidencia: object) -> str:
    from datetime import UTC, datetime, timedelta

    import jwt

    from tests.test_identidade_api import CHAVE

    agora = datetime.now(UTC)
    autenticado = agora - timedelta(minutes=minutos_atras)
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": sujeito,
        "tenant": tenant_id,
        "iat": int(agora.timestamp()),
        "exp": int((agora + timedelta(minutes=10)).timestamp()),
        "auth_time": int(autenticado.timestamp()),
        **(evidencia or {"amr": ["pwd", "otp"]}),
    }
    return jwt.encode(claims, CHAVE, algorithm="RS256")


def test_janela_de_mfa_padrao_e_configuravel() -> None:
    assert Settings(_env_file=None).admin_mfa_janela_minutos == 15
    assert Settings(_env_file=None, admin_mfa_janela_minutos=5).admin_mfa_janela_minutos == 5
    with pytest.raises(ValueError):
        Settings(_env_file=None, admin_mfa_janela_minutos=0)


async def test_super_admin_sem_mfa_e_recusado_em_toda_rota_de_plataforma(
    cliente, sessao_db, tenant_pronto, producao
) -> None:
    """ADR-014: operação humana crítica exige MFA. Toda rota de plataforma grava ou lê outras empresas."""
    import re

    cabecalho = await _operador(sessao_db, tenant_pronto, "SUPER_ADMIN", mfa=False)
    respostas = {}
    for metodo, molde in _rotas_de_plataforma():
        caminho = "/v1" + re.sub(r"\{[^}]+\}", str(uuid.uuid4()), molde)
        resposta = await cliente.request(metodo, caminho, json={}, headers=cabecalho)
        respostas[f"{metodo} {molde}"] = (resposta.status_code, resposta.json().get("codigo"))
    assert set(respostas.values()) == {(403, "ESCOPO_INSUFICIENTE")}, respostas


@pytest.mark.parametrize(
    ("minutos_atras", "janela", "aceito"), [(20, 15, False), (10, 15, True), (10, 5, False)]
)
async def test_mfa_fora_da_janela_e_recusado(
    minutos_atras, janela, aceito, cliente, sessao_db, tenant_pronto, producao
) -> None:
    tenant = await _tenant(sessao_db, tenant_pronto)
    await _vincular(sessao_db, tenant, sujeito="operador-mfa", papel="SUPER_ADMIN")
    producao["settings"] = producao["settings"].model_copy(
        update={"admin_mfa_janela_minutos": janela}
    )
    resposta = await cliente.get(
        "/v1/tenants",
        headers={
            "Authorization": f"Bearer {_token_com_mfa_de(str(tenant.id), 'operador-mfa', minutos_atras)}"
        },
    )
    if aceito:
        assert resposta.status_code == 200, resposta.text
    else:
        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["detail"] == "operação crítica exige autenticação forte recente"


@pytest.mark.parametrize(
    ("evidencia", "acr_mfa", "aceito"),
    [
        ({"amr": ["pwd"]}, "", False),
        ({"amr": []}, "", False),
        ({"acr": "nivel-2"}, "", False),
        ({"acr": "nivel-2"}, " nivel-2 , nivel-3", True),
        ({"acr": "nivel-1"}, "nivel-2", False),
    ],
)
async def test_login_de_um_fator_so_nao_administra_a_plataforma(
    evidencia, acr_mfa, aceito, cliente, sessao_db, tenant_pronto, producao
) -> None:
    """Senha digitada agora é autenticação recente, não MFA."""
    tenant = await _tenant(sessao_db, tenant_pronto)
    await _vincular(sessao_db, tenant, sujeito="operador-mfa", papel="SUPER_ADMIN")
    producao["settings"] = producao["settings"].model_copy(update={"oidc_acr_mfa": acr_mfa})
    token = _token_com_mfa_de(str(tenant.id), "operador-mfa", 0, **evidencia)
    resposta = await cliente.get("/v1/tenants", headers={"Authorization": f"Bearer {token}"})
    assert resposta.status_code == (200 if aceito else 403), resposta.text
