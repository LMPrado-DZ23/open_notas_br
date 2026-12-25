"""Migration 0083 (cota e bloqueio da distribuição DF-e por interessado, ONB-221): reversível, com dado existente.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. As esperas em curso nos controles por tenant (656 e
"sem documentos") vão para o registro do interessado, a mais longa de cada; a vencida fica de fora; a descida devolve o
esquema anterior sem tocar os controles.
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
        # Com resposta 137 antiga, que não distingue `distNSU` de `consNSU`: não pode virar prova de consulta.
        _rodar(
            _executar(
                "update dfe_distribuicao_controle set ultimo_cstat = '137' where tenant_id = $1", um
            )
        )
        # Um controle que já tinha andado na fila: depois da migration ele não pode declarar outro NSU inicial.
        _rodar(_executar(CONTROLE, um, "33000167000101", "-1 minutes", "consumo_indevido"))
        _rodar(
            _executar(
                "update dfe_distribuicao_controle set ultimo_nsu = '000000000000042' where cnpj = '33000167000101'"
            )
        )
        antes = _controles()

        subida = _alembic("upgrade", "head")
        assert subida.returncode == 0, subida.stderr
        linhas = _rodar(
            _executar(
                "select interessado, consultas_pontuais, transmitindo_ate, "
                "bloqueado_ate - now() > interval '30 minutes' as bloqueio_longo, "
                "sem_documentos_ate - now() > interval '20 minutes' as sem_documentos "
                "from dfe_uso_por_interessado order by interessado"
            )
        )
        assert [tuple(linha) for linha in linhas] == [
            # Só a espera de "sem documentos": sem bloqueio.
            ("11222333000181", "[]", None, None, True),
            # Dois tenants no 656: um bloqueio só, o mais longo.
            ("11444777000161", "[]", None, True, None),
        ]
        # O que existia não muda; as colunas novas (as últimas) nascem vazias.
        depois = _controles()
        assert [linha[: len(antes[0])] for linha in depois] == antes
        novas = [linha[len(antes[0]) :] for linha in depois]
        # Só quem já tinha andado na fila passa a constar como tendo recebido dela.
        andado = next(i for i, linha in enumerate(depois) if "33000167000101" in linha)
        assert novas == [("[]", *(None,) * 10, i == andado) for i in range(len(antes))]

        descida = _alembic("downgrade", "0068")
        assert descida.returncode == 0, descida.stderr
        assert _controles() == antes
        assert _rodar(_executar("select to_regclass('dfe_uso_por_interessado') as t"))[0][0] is None
    finally:
        _apagar()
        assert _alembic("upgrade", "head").returncode == 0
