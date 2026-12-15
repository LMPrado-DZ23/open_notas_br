"""Migration 0055 (DC-e): numeração por assinante, protocolo de 16 posições e '99' no CHECK da contingência, e volta.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. O que se prova:

1. a subida **lê** o `CHECK` vigente: um modelo que outro lote tenha posto nele (`'63'`, o do BP-e feito em paralelo)
   continua lá depois da 0055, junto com 99 — a migration não recria uma lista fixa;
2. o protocolo de evento vai a 16 posições e a tabela `numeracao_dce` nasce com os CHECK de série e ambiente;
3. a descida tira só o 99 e volta o protocolo a 15 posições quando nenhum valor passa disso; com um protocolo de 16
   de outro modelo, a coluna fica como está;
4. com numeração de DC-e gravada, a descida recusa e não desfaz nada.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import uuid

import asyncpg
import pytest

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000005501")
DOCUMENTO = uuid.UUID("00000000-0000-0000-0000-000000005502")


def _anterior_a_0055() -> str:
    """`down_revision` lido do arquivo: o teste acompanha o reencadeamento na integração."""
    caminho = RAIZ / "alembic" / "versions" / "0055_dce.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0055", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    assert modulo.revision == "0055"
    return str(modulo.down_revision)


async def _valor(comando: str, *args: object) -> object:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return await conexao.fetchval(comando, *args)
    finally:
        await conexao.close()


async def _executar(comando: str, *args: object) -> None:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        await conexao.execute(comando, *args)
    finally:
        await conexao.close()


def _modelos() -> set[str]:
    definicao = _rodar(
        _valor(
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conname = 'ck_documentos_contingencia_modelo'"
        )
    )
    return set(re.findall(r"'([0-9]{2})'", str(definicao)))


def _tamanho_protocolo() -> int:
    return int(
        _rodar(
            _valor(
                "select character_maximum_length from information_schema.columns "
                "where table_name = 'nfe_eventos' and column_name = 'protocolo_evento'"
            )
        )
    )


def _tabela_existe() -> bool:
    return bool(_rodar(_valor("select to_regclass('numeracao_dce') is not null")))


def _check(modelos: set[str]) -> None:
    lista = ",".join(f"'{modelo}'" for modelo in sorted(modelos))
    _rodar(
        _executar(
            "alter table documentos_contingencia drop constraint ck_documentos_contingencia_modelo; "
            "alter table documentos_contingencia add constraint ck_documentos_contingencia_modelo "
            f"check (modelo in ({lista}))"
        )
    )


async def _semear_tenant() -> None:
    await _executar(
        "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
        "values ($1, 'mig-0055', 'Migração 0055', 'mig0055', 'h-0055')",
        TENANT,
    )


async def _limpar() -> None:
    await _executar("delete from tenants where id = $1", TENANT)


def test_migration_0055_le_o_check_atual_amplia_o_protocolo_e_e_reversivel() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    anterior = _anterior_a_0055()
    assert _alembic("upgrade", "head").returncode == 0
    _rodar(_limpar())
    try:
        descida = _alembic("downgrade", anterior)
        assert descida.returncode == 0, descida.stderr
        antes = _modelos()
        assert "99" not in antes and not _tabela_existe() and _tamanho_protocolo() == 15
        _check(antes | {"63"})  # o BP-e ampliou o CHECK antes da 0055

        subida = _alembic("upgrade", "0055")
        assert subida.returncode == 0, subida.stderr
        assert _modelos() == antes | {"63", "99"}
        assert _tamanho_protocolo() == 16 and _tabela_existe()
        _rodar(_semear_tenant())
        with pytest.raises(asyncpg.CheckViolationError):
            # NT 2024.001 §8.1 (P12-44): série de 0 a 909 na chave com CNPJ.
            _rodar(
                _executar(
                    "insert into numeracao_dce (id, tenant_id, cnpj, serie, tp_amb) "
                    "values ($1, $2, '11222333000181', 910, '2')",
                    uuid.uuid4(),
                    TENANT,
                )
            )

        assert _alembic("downgrade", anterior).returncode == 0
        assert _modelos() == antes | {"63"}
        assert _tamanho_protocolo() == 15 and not _tabela_existe()

        # Um protocolo de 16 de outro modelo (a NFCom) mantém a coluna em 16 na descida.
        _check(antes)
        assert _alembic("upgrade", "head").returncode == 0
        _rodar(
            _executar(
                "insert into fiscal_documents (id, tenant_id, tipo_documento, ambiente, chave) "
                "values ($1, $2, 'nfe', 'homologacao', '4' || repeat('1', 43))",
                DOCUMENTO,
                TENANT,
            )
        )
        _rodar(
            _executar(
                "insert into nfe_eventos (id, tenant_id, fiscal_document_id, tipo_evento, sequencia, "
                "protocolo_evento) values ($1, $2, $3, '110111', 1, '1234567890123456')",
                uuid.uuid4(),
                TENANT,
                DOCUMENTO,
            )
        )
        assert _alembic("downgrade", anterior).returncode == 0
        assert _tamanho_protocolo() == 16
        assert _alembic("upgrade", "head").returncode == 0

        _rodar(
            _executar(
                "insert into numeracao_dce (id, tenant_id, cnpj, serie, tp_amb) "
                "values ($1, $2, '11222333000181', 1, '2')",
                uuid.uuid4(),
                TENANT,
            )
        )
        recusada = _alembic("downgrade", anterior)
        assert recusada.returncode != 0
        assert "downgrade da 0055 recusado" in recusada.stderr
        assert "99" in _modelos() and _tabela_existe(), "downgrade recusado não desfaz nada"
    finally:
        _rodar(_limpar())
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
