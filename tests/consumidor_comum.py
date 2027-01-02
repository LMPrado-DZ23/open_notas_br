"""Apoio dos testes de multiconsumidor (ADR 0015): consumidor, tenant do consumidor, hierarquia e vínculo.

Nenhum segredo fixo: a chave de admin é gerada por processo, e toda credencial vem da própria API.
"""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.core.config import Settings, get_settings

from tests.test_fase2_certificado import SENHA, gerar_pfx

CHAVE_ADMIN = secrets.token_urlsafe(32)
CAB_ADMIN = {"X-Admin-Key": CHAVE_ADMIN}

#: CNPJ sintético com DV válido (raiz 11222333) e uma filial da mesma raiz.
CNPJ_MATRIZ = "11222333000181"
CNPJ_FILIAL = "11222333000262"

CORPO_NFSE = {
    "valor": "10.00",
    "descricao": "Servico prestado por consumidor vinculado",
    "competencia": "2026-11",
    "data_competencia": "2026-11-28",
    "municipio_ibge": "5200258",
}


async def ja_conferida() -> None:
    """Reconferência de quem chama o serviço direto, sem credencial de pedido."""


def ligar_admin(app_teste) -> None:
    """Liga a rota de plataforma (desligada = 404) com uma chave gerada agora."""
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", admin_habilitado=True, admin_api_key=CHAVE_ADMIN, nfse_adapter="mock"
    )


async def criar_consumidor(
    cliente, slug: str | None = None, escopos: list[str] | None = None
) -> dict:
    corpo: dict = {"slug": slug or f"cons-{uuid.uuid4().hex[:8]}", "nome": "Consumidor de teste"}
    if escopos is not None:
        corpo["escopos"] = escopos
    resposta = await cliente.post("/v1/admin/consumidores", json=corpo, headers=CAB_ADMIN)
    assert resposta.status_code == 201, resposta.text
    dados = resposta.json()
    return {
        "id": dados["id"],
        "slug": dados["slug"],
        "chave": dados["credencial"]["chave"],
        "credencial_id": dados["credencial"]["id"],
        "cab": {"X-API-Key": dados["credencial"]["chave"]},
    }


async def ajustar_consumidor(cliente, consumidor: dict, **campos: Any) -> dict:
    """Operação de plataforma: suspender/reativar e definir a cota (`PATCH /v1/admin/consumidores/{id}`)."""
    resposta = await cliente.patch(
        f"/v1/admin/consumidores/{consumidor['id']}", json=campos, headers=CAB_ADMIN
    )
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def criar_tenant(cliente, consumidor: dict, *, escopos: list[str] | None = None) -> dict:
    """Tenant do consumidor; com `escopos`, a chave do tenant é rotacionada para escopo explícito."""
    resposta = await cliente.post(
        "/v1/consumidor/tenants",
        json={"slug": f"tn-{uuid.uuid4().hex[:8]}", "nome": "Tenant do consumidor"},
        headers=consumidor["cab"],
    )
    assert resposta.status_code == 201, resposta.text
    dados = resposta.json()
    chave = dados["api_key"]
    if escopos is not None:
        rotacao = await cliente.post(
            "/v1/me/rotacionar-chave", json={"escopos": escopos}, headers={"X-API-Key": chave}
        )
        assert rotacao.status_code == 200, rotacao.text
        chave = rotacao.json()["api_key"]
    return {"id": dados["id"], "slug": dados["slug"], "cab": {"X-API-Key": chave}}


async def criar_hierarquia(cliente, consumidor: dict, tenant: dict) -> dict:
    """Empresa (raiz 11222333) com um estabelecimento (matriz)."""
    base = f"/v1/consumidor/tenants/{tenant['id']}/empresas"
    empresa = await cliente.post(
        base, json={"cnpj_raiz": CNPJ_MATRIZ[:8], "nome": "Empresa"}, headers=consumidor["cab"]
    )
    assert empresa.status_code == 201, empresa.text
    empresa_id = empresa.json()["id"]
    estab = await cliente.post(
        f"{base}/{empresa_id}/estabelecimentos",
        json={"cnpj": CNPJ_MATRIZ, "nome": "Matriz", "uf": "go"},
        headers=consumidor["cab"],
    )
    assert estab.status_code == 201, estab.text
    return {"empresa_id": empresa_id, "estabelecimento_id": estab.json()["id"]}


async def vincular(cliente, tenant: dict, consumidor: dict, escopos: list[str]) -> dict:
    """O tenant autoriza o consumidor; o consumidor emite a credencial dele para o tenant."""
    autorizado = await cliente.post(
        "/v1/me/vinculos",
        json={"consumidor": consumidor["slug"], "escopos": escopos},
        headers=tenant["cab"],
    )
    assert autorizado.status_code == 201, autorizado.text
    vinculo_id = autorizado.json()["id"]
    credencial = await cliente.post(
        f"/v1/consumidor/vinculos/{vinculo_id}/credencial", headers=consumidor["cab"]
    )
    assert credencial.status_code == 200, credencial.text
    return {"id": vinculo_id, "cab": {"X-API-Key": credencial.json()["api_key"]}}


async def preparar_emissao_nfse(cliente, cab_tenant: dict) -> None:
    """Configuração fiscal e A1 sintético do tenant, para `POST /v1/emissoes` com o adaptador mock."""
    config = await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "municipio_ibge": "5200258",
            "regime_inicio": "2020-01-01",
            "uf": "GO",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010501",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
            "simples_nacional": False,
            "regime_tributario": 3,
        },
        headers=cab_tenant,
    )
    assert config.status_code == 200, config.text
    certificado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cab_tenant,
    )
    assert certificado.status_code in (200, 201), certificado.text


@dataclass(frozen=True, slots=True)
class Ataque:
    """Como atacar a rota. `autenticacao="tenant"`: quem ataca é o tenant de B, não a credencial de B.

    `vinculo` diz de quem é o vínculo atacado: `consumidor` (autorizado **para** A) ou `tenant` (autorizado
    **pelo** tenant de A)."""

    json: dict[str, Any] | None = None
    autenticacao: str = "consumidor"
    vinculo: str = "consumidor"
    params: dict[str, str] = field(default_factory=dict)


ROTAS_MULTICONSUMIDOR: dict[str, Ataque] = {
    "GET /v1/consumidor/tenants/{tenant_id}": Ataque(),
    "GET /v1/consumidor/tenants/{tenant_id}/empresas": Ataque(),
    "POST /v1/consumidor/tenants/{tenant_id}/empresas": Ataque(
        json={"cnpj_raiz": "99888777", "nome": "Invasora"}
    ),
    "GET /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}": Ataque(),
    "GET /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos": Ataque(),
    "POST /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos": Ataque(
        json={"cnpj": "11222333000262"}
    ),
    "GET /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos/{estabelecimento_id}": Ataque(),
    "GET /v1/consumidor/tenants/{tenant_id}/chaves": Ataque(),
    "GET /v1/consumidor/tenants/{tenant_id}/uso/documentos": Ataque(),
    "POST /v1/consumidor/tenants/{tenant_id}/chaves": Ataque(
        json={"nome": "invasora", "escopos": ["leitura"], "dias_validade": None}
    ),
    "DELETE /v1/consumidor/tenants/{tenant_id}/chaves/{chave_id}": Ataque(),
    "POST /v1/consumidor/tenants/{tenant_id}/rotacionar-chave": Ataque(json={}),
    "DELETE /v1/consumidor/credenciais/{credencial_id}": Ataque(),
    "POST /v1/consumidor/vinculos/{vinculo_id}/credencial": Ataque(),
    "DELETE /v1/me/vinculos/{vinculo_id}": Ataque(autenticacao="tenant", vinculo="tenant"),
}
