"""`POST /v1/admin/tenants/{tenant_id}/chave`: a plataforma emite chave nova para um tenant que já existe.

É a saída de quem não pode mais trocar a própria chave, porque a rotação nunca amplia: vencida, revogada ou sem o escopo.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.core.config import Settings, get_settings
from app.core.security import hash_api_key
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.tenants import service as tenant_service
from sqlalchemy import select, update

from tests.consumidor_comum import CAB_ADMIN, CORPO_NFSE, ligar_admin, preparar_emissao_nfse

AMPLA = {"escopos": None, "dias_validade": None}


@pytest.fixture
def admin(app_teste):
    ligar_admin(app_teste)
    yield
    app_teste.dependency_overrides.clear()


def _cab(chave: str) -> dict[str, str]:
    return {"X-API-Key": chave}


async def _tenant(cliente, **chave: Any) -> dict[str, Any]:
    """Tenant com a chave trocada por uma com estes limites."""
    criado = await cliente.post(
        "/v1/tenants",
        json={"slug": f"tn-{uuid.uuid4().hex[:8]}", "nome": "Empresa"},
        headers=CAB_ADMIN,
    )
    assert criado.status_code == 201, criado.text
    trocada = await cliente.post(
        "/v1/me/rotacionar-chave", json=chave, headers=_cab(criado.json()["api_key"])
    )
    assert trocada.status_code == 200, trocada.text
    return {"id": criado.json()["id"], **trocada.json()}


async def _emitir(cliente, tenant_id: str, **corpo: Any) -> Any:
    return await cliente.post(f"/v1/admin/tenants/{tenant_id}/chave", json=corpo, headers=CAB_ADMIN)


async def _trilha(sessao_db) -> list[AuditoriaEvento]:
    return list(
        await sessao_db.scalars(
            select(AuditoriaEvento).where(AuditoriaEvento.acao == "tenant.emitir_chave")
        )
    )


async def test_amplia_escopo_e_prazo_e_a_anterior_morre_na_hora(cliente, admin) -> None:
    tenant = await _tenant(cliente, escopos=["leitura", "emissao"], dias_validade=1)
    vizinho = await _tenant(cliente)

    resposta = await _emitir(
        cliente, tenant["id"], escopos=["leitura", "emissao", "producao"], dias_validade=90
    )

    assert resposta.status_code == 201, resposta.text
    nova = resposta.json()
    assert nova["tenant_id"] == tenant["id"]
    assert nova["api_key"].startswith(nova["api_key_prefix"])
    assert nova["api_key_escopos"] == ["leitura", "emissao", "producao"]
    prazo = datetime.fromisoformat(nova["api_key_expira_em"]) - datetime.now(UTC)
    assert timedelta(days=89) < prazo <= timedelta(days=90)
    assert (await cliente.get("/v1/me", headers=_cab(nova["api_key"]))).status_code == 200
    assert (await cliente.get("/v1/me", headers=_cab(tenant["api_key"]))).status_code == 401
    assert (await cliente.get("/v1/me", headers=_cab(vizinho["api_key"]))).status_code == 200


async def test_devolve_o_acesso_de_chave_vencida_e_de_revogada(cliente, sessao_db, admin) -> None:
    tenant = await _tenant(cliente, dias_validade=1)
    await sessao_db.execute(
        update(Tenant)
        .where(Tenant.id == uuid.UUID(tenant["id"]))
        .values(api_key_expira_em=datetime.now(UTC) - timedelta(minutes=1))
    )
    await sessao_db.commit()
    vencida = await cliente.get("/v1/me", headers=_cab(tenant["api_key"]))
    assert vencida.status_code == 401
    assert "rotacion" not in vencida.json()["detail"], "a vencida não rotaciona a si mesma"

    nova = (await _emitir(cliente, tenant["id"], **AMPLA)).json()
    assert (nova["api_key_escopos"], nova["api_key_expira_em"]) == (None, None)
    assert (await cliente.get("/v1/me", headers=_cab(nova["api_key"]))).status_code == 200

    revogada = await cliente.post(
        f"/v1/admin/tenants/{tenant['id']}/revogar-chave", headers=CAB_ADMIN
    )
    assert revogada.status_code == 200
    outra = (await _emitir(cliente, tenant["id"], **AMPLA)).json()
    assert (await cliente.get("/v1/me", headers=_cab(outra["api_key"]))).status_code == 200
    assert (await cliente.get("/v1/me", headers=_cab(nova["api_key"]))).status_code == 401


async def test_producao_exige_tambem_o_modelo_habilitado(cliente, admin) -> None:
    tenant = await _tenant(cliente, escopos=["leitura", "emissao"])
    chave = (await _emitir(cliente, tenant["id"], escopos=None, dias_validade=None)).json()
    cab = _cab(chave["api_key"])
    await preparar_emissao_nfse(cliente, cab)
    config = await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "municipio_ibge": CORPO_NFSE["municipio_ibge"],
            "regime_inicio": "2020-01-01",
            "uf": "GO",
            "ambiente": "producao",
            "codigo_tributacao_nacional": "010501",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
            "simples_nacional": False,
            "regime_tributario": 3,
        },
        headers=cab,
    )
    assert config.status_code == 200, config.text
    nova = await _emitir(
        cliente, tenant["id"], escopos=["leitura", "emissao", "producao"], dias_validade=None
    )
    cab = _cab(nova.json()["api_key"])
    corpo = {**CORPO_NFSE, "ambiente": "producao"}

    recusada = await cliente.post(
        "/v1/emissoes", json=corpo, headers={**cab, "Idempotency-Key": "producao-1"}
    )
    assert recusada.status_code == 403, recusada.text
    assert recusada.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"

    habilitado = await cliente.put(
        f"/v1/admin/tenants/{tenant['id']}/producao",
        json={"modelos": ["nfse-nacional"]},
        headers=CAB_ADMIN,
    )
    assert habilitado.status_code == 200, habilitado.text
    depois = await cliente.post(
        "/v1/emissoes", json=corpo, headers={**cab, "Idempotency-Key": "producao-2"}
    )
    assert depois.json().get("codigo") != "AMBIENTE_PRODUCAO_NAO_HABILITADO", depois.text


async def test_trilha_com_autor_prefixos_escopos_e_prazo_sem_a_chave(
    cliente, sessao_db, admin
) -> None:
    tenant = await _tenant(cliente, escopos=["leitura"])

    limitada = (await _emitir(cliente, tenant["id"], escopos=["emissao"], dias_validade=7)).json()
    ampla = (await _emitir(cliente, tenant["id"], **AMPLA)).json()

    primeiro, segundo = sorted(
        await _trilha(sessao_db),
        key=lambda e: e.detalhe["prefixo_anterior"] != tenant["api_key_prefix"],
    )
    assert (primeiro.ator, primeiro.resultado) == ("admin", "emitida")
    assert (str(primeiro.tenant_id), primeiro.recurso_id) == (tenant["id"], tenant["id"])
    assert primeiro.detalhe == {
        "prefixo_anterior": tenant["api_key_prefix"],
        "prefixo_novo": limitada["api_key_prefix"],
        "escopos_anteriores": "leitura",
        "escopos": "emissao",
        "expira_em_anterior": "sem prazo",
        "expira_em": datetime.fromisoformat(limitada["api_key_expira_em"]).isoformat(),
    }
    assert segundo.detalhe == {
        "prefixo_anterior": limitada["api_key_prefix"],
        "prefixo_novo": ampla["api_key_prefix"],
        "escopos_anteriores": "emissao",
        "escopos": "sem restrição",
        "expira_em_anterior": datetime.fromisoformat(limitada["api_key_expira_em"]).isoformat(),
        "expira_em": "sem prazo",
    }
    gravado = f"{primeiro.detalhe} {segundo.detalhe}"
    for chave in (tenant["api_key"], limitada["api_key"], ampla["api_key"]):
        assert chave not in gravado and hash_api_key(chave) not in gravado


@pytest.mark.parametrize(
    "corpo",
    [
        {},
        {"escopos": ["leitura"]},
        {"dias_validade": 30},
        {"escopos": ["tudo"], "dias_validade": 30},
        {"escopos": None, "dias_validade": 0},
        {"escopos": None, "dias_validade": 3651},
    ],
)
async def test_pedido_incompleto_ou_invalido_nao_troca_a_chave(cliente, admin, corpo) -> None:
    tenant = await _tenant(cliente)

    assert (await _emitir(cliente, tenant["id"], **corpo)).status_code == 422

    assert (await cliente.get("/v1/me", headers=_cab(tenant["api_key"]))).status_code == 200


async def test_404_igual_ao_das_outras_rotas(cliente, sessao_db, admin) -> None:
    inexistente = uuid.uuid4()

    nova = await _emitir(cliente, str(inexistente), **AMPLA)
    revogar = await cliente.post(
        f"/v1/admin/tenants/{inexistente}/revogar-chave", headers=CAB_ADMIN
    )

    assert nova.status_code == revogar.status_code == 404
    assert nova.json()["detail"] == revogar.json()["detail"] == "tenant não encontrado"
    assert await _trilha(sessao_db) == []


async def test_so_a_administracao_chega_nela(cliente, app_teste, admin) -> None:
    tenant = await _tenant(cliente)
    url = f"/v1/admin/tenants/{tenant['id']}/chave"

    pela_chave = await cliente.post(url, json=AMPLA, headers=_cab(tenant["api_key"]))
    errada = await cliente.post(url, json=AMPLA, headers={"X-Admin-Key": "x" * 32})
    assert (pela_chave.status_code, errada.status_code) == (401, 401)

    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", admin_habilitado=False
    )
    assert (await cliente.post(url, json=AMPLA, headers=CAB_ADMIN)).status_code == 404
    assert (await cliente.get("/v1/me", headers=_cab(tenant["api_key"]))).status_code == 200


async def test_vence_a_rotacao_do_tenant_que_chegou_depois(cliente, admin, monkeypatch) -> None:
    """A rotação do tenant entra com a linha já travada pela emissão: espera, relê e recusa. Vale a chave da plataforma."""
    tenant = await _tenant(cliente)
    original = tenant_service.rotacionar_chave
    rotacoes: list[asyncio.Task[Any]] = []
    travada: list[bool] = []

    async def com_rotacao_no_meio(sessao, tenant_id, **pedido):
        if not rotacoes:
            async with obter_sessionmaker()() as outra:
                livre = await outra.scalar(
                    select(Tenant.id)
                    .where(Tenant.id == tenant_id)
                    .with_for_update(skip_locked=True)
                )
            travada.append(livre is None)
            rotacoes.append(
                asyncio.create_task(
                    cliente.post("/v1/me/rotacionar-chave", headers=_cab(tenant["api_key"]))
                )
            )
        return await original(sessao, tenant_id, **pedido)

    monkeypatch.setattr(tenant_service, "rotacionar_chave", com_rotacao_no_meio)
    nova = await _emitir(cliente, tenant["id"], **AMPLA)
    rotacao = await rotacoes[0]

    assert travada == [True]
    assert (nova.status_code, rotacao.status_code) == (201, 401)
    assert (await cliente.get("/v1/me", headers=_cab(nova.json()["api_key"]))).status_code == 200
