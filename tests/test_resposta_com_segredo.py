"""Resposta que mostra chave ou segredo sai com `Cache-Control: no-store`: nada no caminho a guarda."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, get_args

import pytest
from app.api.deps import resposta_com_segredo
from app.consumidores.escopos import ESCOPOS_CONSUMIDOR_PADRAO
from app.main import app as aplicacao
from fastapi.routing import APIRoute
from pydantic import BaseModel

from tests.consumidor_comum import (
    CAB_ADMIN,
    criar_consumidor,
    criar_tenant,
    ligar_admin,
    vincular,
)
from tests.test_transporte_inventario import _rotas

#: Nomes de campo que levam segredo em claro. `chave` só no modelo da credencial: nos outros é a chave de acesso do documento.
CAMPOS = {"api_key", "webhook_secret", "segredo"}


def _modelos(tipo: Any) -> Iterator[type[BaseModel]]:
    if isinstance(tipo, type) and issubclass(tipo, BaseModel):
        yield tipo
        for campo in tipo.model_fields.values():
            yield from _modelos(campo.annotation)
    for parte in get_args(tipo):
        yield from _modelos(parte)


def _mostra_segredo(rota: APIRoute) -> bool:
    return any(
        CAMPOS & set(modelo.model_fields)
        or modelo.__name__ in {"CredencialConsumidorEmitidaOut", "ChaveDeServicoEmitidaOut"}
        for modelo in _modelos(rota.response_model)
    )


def test_inventario_toda_rota_que_mostra_segredo_usa_a_dependencia() -> None:
    rotas = list(_rotas(aplicacao.routes))
    # Usam o mesmo modelo, com o segredo sempre nulo: a consulta do webhook e o descarte do segredo anterior.
    mostram = {
        f"{metodo} {r.path}" for r in rotas for metodo in r.methods if _mostra_segredo(r)
    } - {
        "GET /me/webhook",
        "GET /consumidor/webhook",
        "POST /consumidor/webhook/confirmar-rotacao",
    }
    protegidas = {
        f"{metodo} {r.path}"
        for r in rotas
        for metodo in r.methods
        if resposta_com_segredo in {d.call for d in r.dependant.dependencies}
    }

    assert mostram == protegidas
    assert len(mostram) == 16


@pytest.fixture
def admin(app_teste):
    ligar_admin(app_teste)
    yield
    app_teste.dependency_overrides.clear()


async def test_cada_rota_responde_com_o_cabecalho(cliente, admin) -> None:
    dono = await criar_consumidor(cliente, escopos=[*ESCOPOS_CONSUMIDOR_PADRAO, "chaves"])
    vinculado, outro = [await criar_consumidor(cliente) for _ in range(2)]
    tenant = await criar_tenant(cliente, dono)
    vinculo = await vincular(cliente, tenant, vinculado, ["leitura"])
    credencial = {"nome": "outra", "escopos": ["leitura"]}
    adicional = {"nome": "leitura", "escopos": ["leitura"], "dias_validade": None}
    webhook = {"url": "https://destino.exemplo.com/hook"}
    pedidos: list[tuple[str, dict[str, Any], dict[str, str]]] = [
        ("/v1/admin/consumidores", {"slug": "nova-conta", "nome": "Conta"}, CAB_ADMIN),
        (f"/v1/admin/consumidores/{dono['id']}/credenciais", credencial, CAB_ADMIN),
        (
            f"/v1/admin/consumidores/{outro['id']}/credenciais/substituir",
            credencial,
            {**CAB_ADMIN, "Idempotency-Key": "troca-0001"},
        ),
        ("/v1/consumidor/credenciais", credencial, dono["cab"]),
        ("/v1/consumidor/webhook", webhook, vinculado["cab"]),
        ("/v1/consumidor/tenants", {"slug": "nova-empresa", "nome": "Empresa"}, dono["cab"]),
        (f"/v1/consumidor/vinculos/{vinculo['id']}/credencial", {}, vinculado["cab"]),
        ("/v1/tenants", {"slug": "avulsa", "nome": "Avulsa"}, CAB_ADMIN),
        ("/v1/me/webhook", webhook, tenant["cab"]),
        ("/v1/me/rotacionar-chave", {}, tenant["cab"]),
        (
            f"/v1/admin/tenants/{tenant['id']}/chave",
            {"escopos": None, "dias_validade": None},
            CAB_ADMIN,
        ),
        (f"/v1/admin/tenants/{tenant['id']}/chaves", adicional, CAB_ADMIN),
        (f"/v1/consumidor/tenants/{tenant['id']}/chaves", adicional, dono["cab"]),
        (f"/v1/consumidor/tenants/{tenant['id']}/rotacionar-chave", {}, dono["cab"]),
    ]

    for rota, corpo, cabecalho in pedidos:
        resposta = await cliente.post(rota, json=corpo, headers=cabecalho)
        assert resposta.status_code in (200, 201), f"{rota}: {resposta.text}"
        assert resposta.headers.get("cache-control") == "no-store", rota
