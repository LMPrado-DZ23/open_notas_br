"""Migration 0099 (índices da venda em `documentos_v2` e `invoices`): sobe, desce e sobe com linhas, e as buscas os usam."""

from __future__ import annotations

import subprocess
import sys
import uuid

import pytest

from tests.test_migration_0088 import _sql
from tests.test_migration_roundtrip import RAIZ, _alembic

TENANT = uuid.UUID("00000000-0000-0000-0000-000000009901")
INDICE = "ix_documentos_v2_tenant_modelo_substitui"
DAS_FATURAS = "ix_invoices_tenant_substitui"


def _definicao(indice: str = INDICE) -> str | None:
    linhas = _sql(
        "select pg_get_indexdef(i.indexrelid) from pg_index i join pg_class c on c.oid = i.indexrelid "
        "where c.relname = $1 and i.indisvalid",
        indice,
    )
    return str(linhas[0][0]) if linhas else None


def _plano(sql: str, *argumentos: object) -> str:
    return "\n".join(str(linha[0]) for linha in _sql(f"explain {sql}", *argumentos))


def _apagar_o_tenant() -> None:
    """Com as referências que a 0091 guarda de cada documento apagado: com elas, a descida da 0091 é recusada."""
    _sql("delete from tenants where id = $1", TENANT)
    _sql("delete from referencias_v2_removidas where tenant_id = $1", TENANT)


@pytest.fixture(autouse=True)
def _banco():
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    _apagar_o_tenant()
    descida = _alembic("downgrade", "0098")
    assert descida.returncode == 0, descida.stderr
    try:
        yield
    finally:
        _apagar_o_tenant()
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr


def test_os_indices_sobem_descem_e_sao_usados() -> None:
    assert _definicao() is None and _definicao(DAS_FATURAS) is None
    _sql(
        "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
        "values ($1, 'mig-0099', 'Migração 0099', 'mig-0099', 'mig-0099')",
        TENANT,
    )
    _sql(
        "insert into documentos_v2 (id, tenant_id, modelo, referencia, hash_pedido, substitui_referencia, ambiente, "
        "estado, calculo) select gen_random_uuid(), $1, 'nfe', 'ref-' || n, 'h', 'ref-' || (n - 1), 'homologacao', "
        "'rejeitado', '{}' from generate_series(1, 3000) n",
        TENANT,
    )
    _sql(
        "insert into invoices (id, tenant_id, idempotency_key, valor_servico, descricao_servico, payload) "
        "select gen_random_uuid(), $1, 'fatura-' || n, 1, 'd', case when n % 10 = 0 "
        "then jsonb_build_object('substitui_invoice_id', 'substituida-' || n) end from generate_series(1, 3000) n",
        TENANT,
    )
    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    definicao = _definicao()
    assert definicao is not None and "(tenant_id, modelo, substitui_referencia)" in definicao
    _sql("analyze documentos_v2")
    _sql("analyze invoices")
    plano = _plano(
        "select * from documentos_v2 where tenant_id = $1 and modelo = 'nfe' "
        "and substitui_referencia in ('ref-1500')",
        TENANT,
    )
    assert INDICE in plano, plano
    # A fatura que substitui outra: só ela entra no índice, e a busca pela substituída não varre as do tenant.
    definicao = _definicao(DAS_FATURAS)
    assert definicao is not None and "IS NOT NULL" in definicao
    plano = _plano(
        "select * from invoices where tenant_id = $1 and payload ->> $2 = $3",
        TENANT,
        "substitui_invoice_id",
        "substituida-1500",
    )
    assert DAS_FATURAS in plano, plano
    assert _alembic("downgrade", "0098").returncode == 0
    assert _definicao() is None and _definicao(DAS_FATURAS) is None


@pytest.mark.parametrize(
    ("indice", "tabela", "coluna"),
    [(INDICE, "documentos_v2", "substitui_referencia"), (DAS_FATURAS, "invoices", "payload")],
)
def test_a_repeticao_refaz_o_indice_que_uma_criacao_interrompida_deixou_invalido(
    indice: str, tabela: str, coluna: str
) -> None:
    _sql(f"create index {indice} on {tabela} (tenant_id)")
    _sql(f"update pg_index set indisvalid = false where indexrelid = '{indice}'::regclass")
    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    definicao = _definicao(indice)
    assert definicao is not None and coluna in definicao


@pytest.mark.parametrize(
    ("comando", "faixa"), [("upgrade", "0098:0099"), ("downgrade", "0099:0098")]
)
def test_nenhum_comando_da_0099_bloqueia_a_escrita(comando: str, faixa: str) -> None:
    gerado = _alembic(comando, faixa, "--sql")
    assert gerado.returncode == 0, gerado.stderr
    comandos = [linha for linha in gerado.stdout.splitlines() if " INDEX " in linha]
    assert comandos and all(" INDEX CONCURRENTLY " in linha for linha in comandos), comandos
