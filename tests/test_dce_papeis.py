"""ONB-181: em que papéis o tenant emite DC-e. O operador declara, `/v2/capacidades` publica em `papeis` (o nome e os
valores que o cliente lê) e a emissão respeita, na v1 e no `/v2`. Rota e PostgreSQL reais.

Fonte: Manual DC-e, Anexo III v1.10, §§1.2 a 1.4. Sem declaração, a emissão segue como antes e `papeis` é nulo.
"""

from __future__ import annotations

import subprocess
import sys

import pytest
from app.core.config import Settings, get_settings
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, Invoice
from sqlalchemy import func, select

from tests import dce_comum as c
from tests.test_dce_v2 import pedido
from tests.test_migration_contingencia_cte import TENANT, _executar, _limpar, _sql
from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar

ADMIN = {"X-Admin-Key": "k" * 40}
PAPEIS = ("emissao_propria", "marketplace", "transportadora")


@pytest.fixture
async def tenant(app_teste, cliente, sessao_db, transporte_falso):
    dados = await c.tenant_dce(cliente, sessao_db)
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", admin_habilitado=True, admin_api_key=ADMIN["X-Admin-Key"]
    )
    yield dados
    app_teste.dependency_overrides.pop(get_settings, None)


def _emissor(papel: str) -> dict:
    """`emissor` e documento coerentes com o papel (a emissão própria é só de CNPJ: C02a-20)."""
    documento = c.documento()
    if papel == "emissao_propria":
        documento["emit"].pop("CPF", None)
        documento["emit"]["CNPJ"] = c.CNPJ
        return {"emissor": {"tipo": papel}, "documento": documento}
    return {"emissor": c.emissor(papel), "documento": documento}


async def _declarar(cliente, tenant, papeis, *, cabecalho=ADMIN):
    return await cliente.put(
        f"/v1/admin/tenants/{tenant['id']}/papeis-dce", json={"papeis": papeis}, headers=cabecalho
    )


async def _publicados(cliente, tenant) -> dict:
    corpo = (await cliente.get("/v2/capacidades", headers=tenant["cabecalho"])).json()
    assert [m["modelo"] for m in corpo["modelos"] if "papeis" in m] == ["dce"]
    return next(m for m in corpo["modelos"] if m["modelo"] == "dce")["papeis"]


async def _emitir(cliente, tenant, papel: str, corpo: dict | None = None):
    corpo = corpo or pedido(**_emissor(papel))
    return await cliente.post(
        "/v2/dce/documentos",
        json=corpo,
        headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]},
    )


async def test_onb_181_capacidades_dizem_os_papeis_deste_tenant(cliente, tenant, sessao_db) -> None:
    assert await _publicados(cliente, tenant) is None

    declarado = await _declarar(cliente, tenant, ["transportadora", "marketplace", "marketplace"])

    assert declarado.status_code == 200, declarado.text
    assert declarado.json() == {
        "tenant_id": tenant["id"],
        "papeis": ["marketplace", "transportadora"],
    }
    assert await _publicados(cliente, tenant) == ["marketplace", "transportadora"]
    outro = await c.tenant_dce(cliente, sessao_db)
    assert await _publicados(cliente, outro) is None
    assert (await _declarar(cliente, tenant, [])).json()["papeis"] == []
    assert await _publicados(cliente, tenant) == []
    await _declarar(cliente, tenant, None)
    assert await _publicados(cliente, tenant) is None
    trilha = await sessao_db.scalars(
        select(AuditoriaEvento.resultado).where(AuditoriaEvento.acao == "tenant.papeis_dce")
    )
    assert sorted(trilha) == ["marketplace,transportadora", "nao_declarado", "nenhum"]


async def test_onb_181_so_o_operador_declara_e_so_papel_que_existe(cliente, tenant) -> None:
    assert (
        await _declarar(cliente, tenant, ["marketplace"], cabecalho=tenant["cabecalho"])
    ).status_code in (401, 403)
    for invalido in (["fisco"], ["ect"], ["proprio"], "marketplace"):
        assert (await _declarar(cliente, tenant, invalido)).status_code == 422
    sem_campo = await cliente.put(
        f"/v1/admin/tenants/{tenant['id']}/papeis-dce", json={}, headers=ADMIN
    )
    assert sem_campo.status_code == 422
    inexistente = {"id": "00000000-0000-0000-0000-000000000001"}
    assert (await _declarar(cliente, inexistente, ["marketplace"])).status_code == 404
    assert await _publicados(cliente, tenant) is None


@pytest.mark.parametrize("papel", PAPEIS)
async def test_onb_181_emissao_v2_so_no_papel_declarado(cliente, tenant, sessao_db, papel) -> None:
    corpo = pedido(**_emissor(papel))
    await _declarar(cliente, tenant, [p for p in PAPEIS if p != papel])

    recusada = await _emitir(cliente, tenant, papel, corpo)

    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
    (detalhe,) = recusada.json()["detalhes"]
    assert (detalhe["campo"], detalhe["capacidade"]) == ("emissor.tipo", f"papel={papel}")
    assert "Anexo III" in detalhe["regra"]
    for tabela in (DocumentoV2, FiscalDocument):
        assert await sessao_db.scalar(select(func.count()).select_from(tabela)) == 0
    # A referência fica livre: declarado o papel, o mesmo pedido emite com o número 1.
    await _declarar(cliente, tenant, [papel])
    emitida = await _emitir(cliente, tenant, papel, corpo)
    assert emitida.status_code == 201 and emitida.json()["numero"] == 1, emitida.text
    # Retirado o papel, a repetição ainda devolve a DC-e gravada.
    await _declarar(cliente, tenant, [])
    repetida = await _emitir(cliente, tenant, papel, corpo)
    assert repetida.status_code == 200 and repetida.json()["chave"] == emitida.json()["chave"]


@pytest.mark.parametrize("papel", PAPEIS)
async def test_onb_181_sem_declaracao_a_emissao_segue_como_antes(cliente, tenant, papel) -> None:
    emitida = await _emitir(cliente, tenant, papel)
    assert emitida.status_code == 201, emitida.text


async def test_onb_181_v1_gera_e_emite_so_no_papel_declarado(
    cliente, tenant, sessao_db, transporte_falso
) -> None:
    async def autorizador(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return c.ret_dce(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autorizador
    await _declarar(cliente, tenant, ["transportadora"])
    marketplace = {"serie": 1, **_emissor("marketplace")}
    for rota in ("/v1/dce", "/v1/dce/emitir"):
        recusada = await cliente.post(
            rota, json=marketplace, headers=c.com_idempotencia(tenant["cabecalho"])
        )
        assert recusada.status_code == 409, recusada.text
        assert recusada.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
    for tabela in (FiscalDocument, Invoice):
        assert await sessao_db.scalar(select(func.count()).select_from(tabela)) == 0
    aceita = await cliente.post(
        "/v1/dce/emitir",
        json={"serie": 1, **_emissor("transportadora")},
        headers=c.com_idempotencia(tenant["cabecalho"]),
    )
    assert aceita.status_code == 200 and aceita.json()["numero"] == 1, aceita.text


def test_migration_0084_vai_e_volta_com_tenant_existente() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    coluna = (
        "select count(*) from information_schema.columns "
        "where table_name = 'tenants' and column_name = $1"
    )
    # Pela última e depois por nome: o banco pode ter ficado em qualquer versão, conforme o arquivo que rodou antes.
    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    _rodar(_limpar())
    try:
        descida = _alembic("downgrade", "0079")
        assert descida.returncode == 0, descida.stderr
        assert _rodar(_sql(coluna, "papeis_dce")) == 0
        _rodar(
            _executar(
                "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
                f"values ('{TENANT}', 'mig-0084', 'Migração 0084', 'mig0084', 'h-0084')"
            )
        )
        assert _alembic("upgrade", "0084").returncode == 0
        assert (
            _rodar(_sql("select papeis_dce is null from tenants where slug = $1", "mig-0084"))
            is True
        )
        assert _alembic("downgrade", "0079").returncode == 0
        assert _rodar(_sql("select count(*) from tenants where slug = $1", "mig-0084")) == 1
    finally:
        _rodar(_limpar())
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
