"""Migration 0045 (multiconsumidor, 2ª fatia): segura com dados, reversível e recusando perder dado.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. O que se prova:

1. entrega de webhook, item de DLQ e escopo de RBAC que existiam **antes** da 0045 sobrevivem, com
   `consumidor_id` nulo (entrega para o tenant, como sempre);
2. a unicidade do fato por destino: o mesmo `(tenant, chave_evento)` não duplica para o tenant, pode existir uma
   vez para um consumidor, e `chave_evento` nula continua sem deduplicar (duas linhas antigas assim sobem);
3. vínculo de RBAC órfão (empresa que não existe) **não** é anulado — anular ampliaria a permissão para o tenant
   inteiro — e a FK fica `NOT VALID` (vale para escrita nova); sem órfão, a FK sai validada;
4. com dado nas colunas novas o downgrade recusa e não desfaz nada; sem ele, desfaz e devolve a unicidade antiga.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import uuid

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

PADRAO = uuid.UUID("00000000-0000-4000-8000-000000000001")
TENANT = uuid.UUID("00000000-0000-0000-0000-000000004401")
ENTREGA_1 = uuid.UUID("00000000-0000-0000-0000-000000004402")
ENTREGA_2 = uuid.UUID("00000000-0000-0000-0000-000000004403")
ENTREGA_3 = uuid.UUID("00000000-0000-0000-0000-000000004404")
ITEM_DLQ = uuid.UUID("00000000-0000-0000-0000-000000004405")
USUARIO = uuid.UUID("00000000-0000-0000-0000-000000004406")
PAPEL = uuid.UUID("00000000-0000-0000-0000-000000004407")
VINCULO_ORFAO = uuid.UUID("00000000-0000-0000-0000-000000004408")
EMPRESA_INEXISTENTE = uuid.UUID("00000000-0000-0000-0000-000000004409")
FKS_RBAC = (
    "fk_usuario_papeis_empresa_tenant",
    "fk_usuario_papeis_estabelecimento_tenant",
    "fk_usuario_papeis_usuario_tenant",
)


def _anterior_a_0045() -> str:
    caminho = RAIZ / "alembic" / "versions" / "0045_multiconsumidor_backend.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0045", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    assert modulo.revision == "0045"
    return str(modulo.down_revision)


async def _conectar() -> asyncpg.Connection:
    return await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))


async def _limpar() -> None:
    conexao = await _conectar()
    try:
        await conexao.execute("delete from tenants where id = $1", TENANT)
        await conexao.execute("delete from papeis where id = $1", PAPEL)
    finally:
        await conexao.close()


async def _semear_antes() -> None:
    """Dado do esquema 0043: duas entregas sem chave (não deduplicam), uma com chave, DLQ e RBAC órfão."""
    conexao = await _conectar()
    try:
        await conexao.execute(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            "values ($1, 'mig-0045', 'Migração 0045', 'mig0045', 'h-0045')",
            TENANT,
        )
        for entrega, chave in ((ENTREGA_1, None), (ENTREGA_2, None), (ENTREGA_3, "fato:1")):
            await conexao.execute(
                "insert into webhook_deliveries (id, tenant_id, tipo_evento, chave_evento, url_destino, payload) "
                "values ($1, $2, 'nfse.autorizada', $3, 'https://x.example.com', '{}'::jsonb)",
                entrega,
                TENANT,
                chave,
            )
        await conexao.execute(
            "insert into dlq (id, tenant_id, fila, payload) values ($1, $2, 'webhook', '{}'::jsonb)",
            ITEM_DLQ,
            TENANT,
        )
        await conexao.execute(
            "insert into usuarios (id, tenant_id, provedor, sujeito, ativo) values ($1, $2, 'idp', 'u', true)",
            USUARIO,
            TENANT,
        )
        await conexao.execute(
            "insert into papeis (id, nome, sistema) values ($1, 'MIG_0045', true)", PAPEL
        )
        await conexao.execute(
            "insert into usuario_papeis (id, usuario_id, papel_id, empresa_id) values ($1, $2, $3, $4)",
            VINCULO_ORFAO,
            USUARIO,
            PAPEL,
            EMPRESA_INEXISTENTE,
        )
    finally:
        await conexao.close()


async def _estado() -> dict[str, object]:
    conexao = await _conectar()
    try:
        coluna = bool(
            await conexao.fetchval(
                "select 1 from information_schema.columns "
                "where table_name = 'webhook_deliveries' and column_name = 'consumidor_id'"
            )
        )
        estado: dict[str, object] = {
            "coluna": coluna,
            "entregas": await conexao.fetchval(
                "select count(*) from webhook_deliveries where tenant_id = $1", TENANT
            ),
            "dlq": await conexao.fetchval("select count(*) from dlq where id = $1", ITEM_DLQ),
            "orfao": await conexao.fetchval(
                "select empresa_id from usuario_papeis where id = $1", VINCULO_ORFAO
            ),
            "tenant_do_papel": await conexao.fetchval(
                "select to_jsonb(p) ->> 'tenant_id' from usuario_papeis p where id = $1",
                VINCULO_ORFAO,
            ),
            "fks_rbac": {
                linha["conname"]: linha["convalidated"]
                for linha in await conexao.fetch(
                    "select conname, convalidated from pg_constraint where conname = any($1::text[])",
                    list(FKS_RBAC),
                )
            },
        }
        if coluna:
            estado["destinos"] = await conexao.fetchval(
                "select count(*) from webhook_deliveries where tenant_id = $1 and consumidor_id is null",
                TENANT,
            )
        return estado
    finally:
        await conexao.close()


async def _inserir_entrega(chave: str, consumidor: uuid.UUID | None) -> str | None:
    """Insere a entrega e devolve o nome da constraint violada, ou `None` se entrou."""
    conexao = await _conectar()
    try:
        colunas = "id, tenant_id, tipo_evento, chave_evento, url_destino, payload"
        valores = "$1, $2, 'nfse.autorizada', $3, 'https://x.example.com', '{}'::jsonb"
        argumentos: list[object] = [uuid.uuid4(), TENANT, chave]
        if consumidor is not None:
            colunas += ", consumidor_id"
            valores += ", $4"
            argumentos.append(consumidor)
        await conexao.execute(
            f"insert into webhook_deliveries ({colunas}) values ({valores})", *argumentos
        )
        return None
    except asyncpg.UniqueViolationError as exc:
        return exc.constraint_name
    finally:
        await conexao.close()


def test_migration_0045_preserva_dado_e_e_reversivel() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    anterior = _anterior_a_0045()
    assert anterior == "0044"

    assert _alembic("upgrade", "head").returncode == 0
    _rodar(_limpar())
    try:
        assert _alembic("downgrade", anterior).returncode == 0
        _rodar(_semear_antes())

        subida = _alembic("upgrade", "head")
        assert subida.returncode == 0, subida.stderr
        depois = _rodar(_estado())
        assert depois["coluna"] is True
        assert depois["entregas"] == 3 and depois["destinos"] == 3, (
            "entrega antiga continua do tenant"
        )
        assert depois["dlq"] == 1
        assert depois["orfao"] == EMPRESA_INEXISTENTE, (
            "órfão não é anulado: escopo nulo é o tenant inteiro"
        )
        assert depois["fks_rbac"] == {
            "fk_usuario_papeis_empresa_tenant": False,
            "fk_usuario_papeis_estabelecimento_tenant": True,
            "fk_usuario_papeis_usuario_tenant": True,
        }
        assert depois["tenant_do_papel"] == str(TENANT), (
            "o vínculo antigo recebe o tenant do usuário"
        )

        assert _rodar(_inserir_entrega("fato:1", None)) == (
            "uq_webhook_deliveries_tenant_chave_evento_tenant"
        )
        assert _rodar(_inserir_entrega("fato:1", PADRAO)) is None, "o mesmo fato, outro destino"
        assert _rodar(_inserir_entrega("fato:1", PADRAO)) == (
            "uq_webhook_deliveries_tenant_chave_evento_consumidor"
        )

        recusada = _alembic("downgrade", anterior)
        assert recusada.returncode != 0
        assert "downgrade da 0045 recusado" in recusada.stderr
        assert "webhook_deliveries.consumidor_id" in recusada.stderr
        assert _rodar(_estado())["coluna"] is True, "downgrade recusado não pode desfazer nada"

        _rodar(_apagar_entregas_de_consumidor())
        descida = _alembic("downgrade", anterior)
        assert descida.returncode == 0, descida.stderr
        revertido = _rodar(_estado())
        assert revertido["coluna"] is False and revertido["fks_rbac"] == {}
        assert revertido["entregas"] == 3 and revertido["orfao"] == EMPRESA_INEXISTENTE
        assert (
            _rodar(_inserir_entrega("fato:1", None)) == "uq_webhook_deliveries_tenant_chave_evento"
        )
    finally:
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
        _rodar(_limpar())

    # Sem órfão, a FK do escopo sai validada (o caminho de banco novo, sem RBAC antigo).
    assert _alembic("downgrade", anterior).returncode == 0
    assert _alembic("upgrade", "head").returncode == 0
    assert set(_rodar(_estado())["fks_rbac"].values()) == {True}


async def _apagar_entregas_de_consumidor() -> None:
    conexao = await _conectar()
    try:
        await conexao.execute("delete from webhook_deliveries where consumidor_id is not null")
    finally:
        await conexao.close()
