"""Migration 0052 (BP-e): `numeracao_bpe`, e '63' nos CHECK de modelo de `webservices_sefaz` e de
`documentos_contingencia`, lidos do banco; e a volta.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. O que se prova:

1. a subida **lê** os dois `CHECK`: um modelo que outro lote tenha posto neles (aqui, `'59'` de mentira) continua lá
   depois da 0052, junto com 63 — a migration não recria uma lista fixa;
2. a descida tira só o 63, apaga os endpoints de modelo 63 (catálogo recarregável) e a tabela nova;
3. com numeração de BP-e reservada, ou com BP-e em contingência, a descida recusa e não desfaz nada.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import uuid

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000005201")
DOCUMENTO = uuid.UUID("00000000-0000-0000-0000-000000005202")
CHAVE = "43261211222333000181630010000000011123456785"
CHECKS = {
    "webservices_sefaz": "%ck_webservices_sefaz_modelo",
    "documentos_contingencia": "%ck_documentos_contingencia_modelo",
}


def _anterior_a_0052() -> str:
    """`down_revision` lido do arquivo: o teste acompanha o reencadeamento na integração."""
    caminho = RAIZ / "alembic" / "versions" / "0052_bpe.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0052", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    assert modulo.revision == "0052"
    return str(modulo.down_revision)


async def _sql(comando: str, *args: object, buscar: bool = True) -> object:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        if buscar:
            return await conexao.fetchval(comando, *args)
        await conexao.execute(comando, *args)
        return None
    finally:
        await conexao.close()


def _modelos(tabela: str) -> set[str]:
    definicao = _rodar(
        _sql(
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conrelid = cast($1 as regclass) and conname like $2",
            tabela,
            CHECKS[tabela],
        )
    )
    return set(re.findall(r"'([0-9]{2})'", str(definicao)))


def _nome(tabela: str) -> str:
    return str(
        _rodar(
            _sql(
                "select conname from pg_constraint where conrelid = cast($1 as regclass) and conname like $2",
                tabela,
                CHECKS[tabela],
            )
        )
    )


def _acrescentar_59(tabela: str) -> None:
    """Outro lote ampliou o CHECK antes da 0052."""
    nome, lista = _nome(tabela), ",".join(f"'{m}'" for m in sorted(_modelos(tabela) | {"59"}))
    _rodar(
        _sql(
            f"alter table {tabela} drop constraint {nome}; "
            f"alter table {tabela} add constraint {nome} check (modelo in ({lista}))",
            buscar=False,
        )
    )


def _tabela_existe() -> bool:
    return bool(_rodar(_sql("select to_regclass('numeracao_bpe') is not null")))


async def _semear_tenant() -> None:
    await _sql(
        "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
        "values ($1, 'mig-0052', 'Migração 0052', 'mig0052', 'h-0052')",
        TENANT,
        buscar=False,
    )


async def _limpar() -> None:
    await _sql("delete from tenants where id = $1", TENANT, buscar=False)
    await _sql("delete from webservices_sefaz where uf = 'RS' and modelo = '63'", buscar=False)


def test_migration_0052_le_os_checks_e_e_reversivel() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    anterior = _anterior_a_0052()
    assert _alembic("upgrade", "head").returncode == 0
    _rodar(_limpar())
    try:
        descida = _alembic("downgrade", anterior)
        assert descida.returncode == 0, descida.stderr
        assert not _tabela_existe()
        antes = {tabela: _modelos(tabela) for tabela in CHECKS}
        assert all("63" not in modelos for modelos in antes.values())
        for tabela in CHECKS:
            _acrescentar_59(tabela)

        subida = _alembic("upgrade", "0052")
        assert subida.returncode == 0, subida.stderr
        assert _tabela_existe()
        for tabela in CHECKS:
            assert _modelos(tabela) == antes[tabela] | {"59", "63"}
        # Subir de novo sobre um CHECK que já tem o 63 não o repete.
        assert _alembic("downgrade", anterior).returncode == 0
        for tabela in CHECKS:
            assert _modelos(tabela) == antes[tabela] | {"59"}

        assert _alembic("upgrade", "0052").returncode == 0
        _rodar(
            _sql(
                "insert into webservices_sefaz (uf, ambiente, servico, url, versao_soap, fonte_url, modelo) "
                "values ('RS', '2', 'BPeRecepcao', 'https://a.test/ws', '1.2', 'https://fonte.test', '63')",
                buscar=False,
            )
        )
        _rodar(_semear_tenant())
        _rodar(
            _sql(
                "insert into numeracao_bpe (id, tenant_id, cnpj, serie, tp_amb, proximo_numero) "
                "values ($1, $2, '11222333000181', 1, '2', 2)",
                uuid.uuid4(),
                TENANT,
                buscar=False,
            )
        )
        com_numero = _alembic("downgrade", anterior)
        assert com_numero.returncode != 0 and "numeração de BP-e gravada" in com_numero.stderr
        assert _tabela_existe() and "63" in _modelos("webservices_sefaz"), "recusa não desfaz nada"

        _rodar(_sql("delete from numeracao_bpe", buscar=False))
        _rodar(
            _sql(
                "insert into fiscal_documents (id, tenant_id, tipo_documento, ambiente, chave) "
                "values ($1, $2, 'bpe', 'homologacao', $3)",
                DOCUMENTO,
                TENANT,
                CHAVE,
                buscar=False,
            )
        )
        _rodar(
            _sql(
                "insert into documentos_contingencia (id, tenant_id, fiscal_document_id, modelo, chave, tp_emis, "
                "uf, ambiente, autorizador, emitido_em) "
                "values ($1, $2, $3, '63', $4, '2', 'RS', '2', 'normal', now())",
                uuid.uuid4(),
                TENANT,
                DOCUMENTO,
                CHAVE,
                buscar=False,
            )
        )
        em_contingencia = _alembic("downgrade", anterior)
        assert em_contingencia.returncode != 0 and "BP-e em contingência" in em_contingencia.stderr

        _rodar(_sql("delete from tenants where id = $1", TENANT, buscar=False))
        limpa = _alembic("downgrade", anterior)
        assert limpa.returncode == 0, limpa.stderr
        assert _rodar(_sql("select count(*) from webservices_sefaz where modelo = '63'")) == 0
    finally:
        _rodar(_limpar())
        for tabela in CHECKS:
            if "59" in _modelos(tabela):
                nome, lista = (
                    _nome(tabela),
                    ",".join(f"'{m}'" for m in sorted(_modelos(tabela) - {"59"})),
                )
                _rodar(
                    _sql(
                        f"alter table {tabela} drop constraint {nome}; "
                        f"alter table {tabela} add constraint {nome} check (modelo in ({lista}))",
                        buscar=False,
                    )
                )
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
