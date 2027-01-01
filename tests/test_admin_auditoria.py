"""Regressão: ações de administração deixam trilha persistida.

A tabela `auditoria_eventos` é append-only por trigger e já era usada nas rotas fiscais. As rotas de
plataforma — criar tenant, revogar chave e reprocessar DLQ — não gravavam nada: "quem revogou a
credencial e quando" só existia em log, que rotaciona.
"""

from __future__ import annotations

import pytest
from app.core.config import Settings, get_settings
from app.db.models.auditoria import AuditoriaEvento
from sqlalchemy import select

from tests.test_admin_dlq import CHAVE_ADMIN, criar_tenant


@pytest.fixture
async def com_admin(app_teste):
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", admin_habilitado=True, admin_api_key=CHAVE_ADMIN
    )
    yield
    app_teste.dependency_overrides.clear()


async def _eventos(sessao, acao: str) -> list[dict]:
    """Lê colunas direto: instância ORM expirada dispararia IO fora do await."""
    resultado = await sessao.execute(
        select(
            AuditoriaEvento.recurso_id,
            AuditoriaEvento.recurso_tipo,
            AuditoriaEvento.ator,
            AuditoriaEvento.resultado,
            AuditoriaEvento.tenant_id,
            AuditoriaEvento.detalhe,
        ).where(AuditoriaEvento.acao == acao)
    )
    return [dict(linha._mapping) for linha in resultado.all()]


async def test_criar_tenant_gera_evento(cliente, com_admin, sessao_db) -> None:
    resposta = await cliente.post(
        "/v1/tenants",
        json={"slug": "auditoria-admin", "nome": "Auditoria Admin LTDA"},
        headers={"X-Admin-Key": CHAVE_ADMIN},
    )
    assert resposta.status_code == 201, resposta.text

    eventos = await _eventos(sessao_db, "tenant.criar")
    assert eventos, "criação de tenant não gerou evento de auditoria"
    evento = eventos[-1]
    assert evento["recurso_id"] == resposta.json()["id"]
    assert evento["recurso_tipo"] == "tenant"
    assert evento["ator"] == "admin"


async def test_revogar_chave_gera_evento(cliente, com_admin, sessao_db) -> None:
    tenant = await criar_tenant(sessao_db, "auditoria-revoga")
    await sessao_db.commit()

    prefixo = tenant.api_key_prefix
    resposta = await cliente.post(
        f"/v1/admin/tenants/{tenant.id}/revogar-chave",
        headers={"X-Admin-Key": CHAVE_ADMIN},
    )
    assert resposta.status_code == 200, resposta.text

    eventos = await _eventos(sessao_db, "tenant.revogar_chave")
    assert eventos, "revogação de chave não gerou evento de auditoria"
    assert eventos[-1]["recurso_id"] == str(tenant.id)
    assert eventos[-1]["resultado"] == "revogada"
    assert eventos[-1]["ator"] == "admin"
    assert eventos[-1]["detalhe"].pop("revogada_em")
    assert eventos[-1]["detalhe"] == {"prefixo_anterior": prefixo}


async def test_replay_de_dlq_gera_evento(cliente, com_admin, sessao_db) -> None:
    from app.db.models.dlq import ItemDLQ, StatusDLQ

    tenant = await criar_tenant(sessao_db, "auditoria-dlq")
    item = ItemDLQ(
        tenant_id=tenant.id,
        fila="webhooks",
        payload={"fila": "webhooks"},
        status=StatusDLQ.PENDENTE,
        tentativas=3,
    )
    sessao_db.add(item)
    await sessao_db.commit()

    resposta = await cliente.post(
        f"/v1/admin/dlq/{item.id}/replay?tenant_id={tenant.id}",
        headers={"X-Admin-Key": CHAVE_ADMIN},
    )
    assert resposta.status_code == 200, resposta.text

    eventos = await _eventos(sessao_db, "dlq.replay")
    assert eventos, "replay de DLQ não gerou evento de auditoria"
    assert eventos[-1]["recurso_id"] == str(item.id)
    assert eventos[-1]["tenant_id"] == tenant.id


async def test_revogar_sem_chave_de_admin_nao_gera_evento(cliente, sessao_db) -> None:
    tenant = await criar_tenant(sessao_db, "auditoria-sem-admin")
    await sessao_db.commit()

    resposta = await cliente.post(
        f"/v1/admin/tenants/{tenant.id}/revogar-chave",
        headers={"X-Admin-Key": "chave-errada"},
    )
    assert resposta.status_code in (401, 404), resposta.text
    eventos = await _eventos(sessao_db, "tenant.revogar_chave")
    assert eventos == []
