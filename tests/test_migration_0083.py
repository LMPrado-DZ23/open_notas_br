"""Migration 0083 (cota e bloqueio da distribuição DF-e por interessado, ONB-221): reversível, com dado existente.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. A espera de consumo indevido em curso nos controles de
dois tenants do mesmo CNPJ vira um bloqueio só, o mais longo; a vencida e a de "sem documentos" ficam de fora; a
descida devolve o esquema anterior sem tocar os controles.
"""

from __future__ import annotations

import subprocess
import sys
import uuid

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANTS = (
    uuid.UUID("00000000-0000-0000-0000-000000008301"),
    uuid.UUID("00000000-0000-0000-0000-000000008302"),
)
CONTROLE = (
    "insert into dfe_distribuicao_controle (id, tenant_id, documento, cnpj, ambiente, proxima_consulta_em, "
    "motivo_espera) values (gen_random_uuid(), $1, 'nfe', $2, '2', now() + $3::text::interval, $4)"
)


async def _executar(sql: str, *argumentos: object) -> list[asyncpg.Record]:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return await conexao.fetch(sql, *argumentos)
    finally:
        await conexao.close()


def _controles() -> list[tuple[object, ...]]:
    linhas = _rodar(
        _executar(
            "select * from dfe_distribuicao_controle where tenant_id = any($1::uuid[]) "
            "order by tenant_id, cnpj",
            list(TENANTS),
        )
    )
    return [tuple(linha) for linha in linhas]


def _apagar() -> None:
    _rodar(_executar("delete from tenants where id = any($1::uuid[])", list(TENANTS)))


def test_espera_em_curso_vira_um_bloqueio_por_interessado_e_a_descida_preserva_os_controles() -> (
    None
):
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    _apagar()
    assert _alembic("downgrade", "0068").returncode == 0
    try:
        for indice, tenant in enumerate(TENANTS):
            _rodar(
                _executar(
                    "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
                    "values ($1, $2, 'Migração 0083', $2, $2)",
                    tenant,
                    f"mig-0083-{indice}",
                )
            )
        um, outro = TENANTS
        for argumentos in (
            (um, "11444777000161", "20 minutes", "consumo_indevido"),
            (outro, "11444777000161", "40 minutes", "consumo_indevido"),
            (um, "11222333000181", "-1 minutes", "consumo_indevido"),
            (outro, "11222333000181", "30 minutes", "sem_documentos"),
        ):
            _rodar(_executar(CONTROLE, *argumentos))
        antes = _controles()

        subida = _alembic("upgrade", "head")
        assert subida.returncode == 0, subida.stderr
        (bloqueio,) = _rodar(
            _executar(
                "select interessado, consultas_pontuais, "
                "bloqueado_ate - now() > interval '30 minutes' as o_mais_longo "
                "from dfe_uso_por_interessado"
            )
        )
        assert tuple(bloqueio) == ("11444777000161", "[]", True)
        assert _controles() == antes

        descida = _alembic("downgrade", "0068")
        assert descida.returncode == 0, descida.stderr
        assert _controles() == antes
        assert _rodar(_executar("select to_regclass('dfe_uso_por_interessado') as t"))[0][0] is None
    finally:
        _apagar()
        assert _alembic("upgrade", "head").returncode == 0
