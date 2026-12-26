"""Migrations 0081 (`nfe_manifestacoes.proc_evento`) e 0082 (`pedidos_evento_recebido`, `ultimo_envio_em`) no banco dedicado.

O que já existia atravessa a subida sem mudar, o `alembic check` fica limpo, a descida recusa quando apagaria prova ou
pedido e, sem eles, desfaz e refaz.
"""

from __future__ import annotations

import subprocess
import sys
import uuid

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000008101")
DOCUMENTO = uuid.UUID("00000000-0000-0000-0000-000000008102")
EVENTO = uuid.UUID("00000000-0000-0000-0000-000000008103")
CHAVE = "52261211222333000181570010000000012000000013"
ANTERIOR = "0080"


async def _executar(*comandos: tuple[str, tuple[object, ...]]) -> None:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        for comando, valores in comandos:
            await conexao.execute(comando, *valores)
    finally:
        await conexao.close()


async def _valor(consulta: str) -> object:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return await conexao.fetchval(consulta)
    finally:
        await conexao.close()


def _manifestacao() -> tuple[object, ...]:
    linha = _rodar(
        _valor(
            "select (tipo_evento, sequencia, cstat, protocolo, xml_evento)::text from nfe_manifestacoes "
            f"where tenant_id = '{TENANT}'"
        )
    )
    return (linha,)


def _tem_coluna() -> bool:
    return bool(
        _rodar(
            _valor(
                "select count(*) from information_schema.columns where table_schema = current_schema() "
                "and table_name = 'nfe_manifestacoes' and column_name = 'proc_evento'"
            )
        )
    )


def _tem_tabela() -> bool:
    return bool(_rodar(_valor("select to_regclass('pedidos_evento_recebido') is not null")))


def _tem_o_instante_do_envio() -> bool:
    """A coluna nas duas tabelas de evento e o índice da trilha: vêm e vão juntos."""
    colunas = _rodar(
        _valor(
            "select count(*) from information_schema.columns where table_schema = current_schema() "
            "and column_name = 'ultimo_envio_em'"
        )
    )
    indice = _rodar(_valor("select to_regclass('ix_auditoria_eventos_tenant_recurso') is not null"))
    assert (colunas, indice) in ((0, False), (2, True))
    return bool(indice)


def _recusa(destino: str) -> None:
    recusada = _alembic("downgrade", destino)
    assert recusada.returncode != 0
    assert "downgrade recusado" in recusada.stderr + recusada.stdout


def test_migrations_0081_e_0082_preservam_o_dado_e_recusam_apagar_prova() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    # O banco dedicado pode já estar na cabeça, deixado por outro teste de migration.
    assert _alembic("upgrade", "head").returncode == 0
    assert _alembic("downgrade", ANTERIOR).returncode == 0
    assert not _tem_coluna() and not _tem_tabela() and not _tem_o_instante_do_envio()
    try:
        _rodar(
            _executar(
                (
                    "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
                    "values ($1, 'mig-0081', 'Migração 0081', 'mig0081', 'h-0081')",
                    (TENANT,),
                ),
                (
                    "insert into nfe_manifestacoes (id, tenant_id, chave, tipo_evento, sequencia, ambiente, cstat, "
                    "protocolo, xml_evento) values ($1, $1, $2, '210200', 1, '2', '135', '891260000000001', '<x/>')",
                    (TENANT, CHAVE),
                ),
                (
                    "insert into documentos_recebidos (id, tenant_id, modelo, direcao, cnpj, ambiente, chave, nsu, "
                    "tipo, situacao, xml_completo) values ($1, $2, 'cte', 'recebido', '11222333000181', '2', $3, "
                    "'1', 'completo', 'autorizada', '<x/>')",
                    (DOCUMENTO, TENANT, CHAVE),
                ),
                (
                    "insert into eventos_recebido (id, tenant_id, documento_recebido_id, tipo_evento, sequencia) "
                    "values ($1, $2, $3, '610110', 1)",
                    (EVENTO, TENANT, DOCUMENTO),
                ),
                (
                    "insert into eventos_recebido (id, tenant_id, documento_recebido_id, tipo_evento, sequencia, "
                    "cstat, proc_evento) values ($1, $1, $2, '610110', 2, '135', '<p/>')",
                    (TENANT, DOCUMENTO),
                ),
                ("update eventos_recebido set created_at = now() - interval '1 day'", ()),
            )
        )
        antes = _manifestacao()
        assert _alembic("upgrade", "head").returncode == 0
        assert _tem_coluna() and _tem_tabela() and _tem_o_instante_do_envio()
        # Sem prova, o último envio da versão anterior é desconhecido e não é posterior à subida; com prova, nada a decidir.
        assert _rodar(
            _valor(
                "select array_agg(ultimo_envio_em > now() - interval '10 minutes' order by sequencia) "
                "from eventos_recebido"
            )
        ) == [True, None]
        assert _rodar(
            _valor(
                "select bool_and(created_at < now() - interval '23 hours') from eventos_recebido"
            )
        )
        assert _manifestacao() == antes
        # A ordem do que já existia é a da gravação, e a mesma sequência cabe em cada ambiente.
        assert _rodar(_valor("select bool_and(enviado_em = created_at) from nfe_manifestacoes"))
        outra = (
            "insert into nfe_manifestacoes (id, tenant_id, chave, tipo_evento, sequencia, ambiente, cstat, xml_evento) "
            "values ($1, $2, $3, '210200', 1, '1', '135', '<x/>')"
        )
        _rodar(_executar((outra, (EVENTO, TENANT, CHAVE))))
        assert _alembic("downgrade", ANTERIOR).returncode != 0
        _rodar(_executar(("delete from nfe_manifestacoes where ambiente = '1'", ())))
        assert _alembic("upgrade", "head").returncode == 0
        conferencia = _alembic("check")
        assert conferencia.returncode == 0, conferencia.stdout + conferencia.stderr

        _rodar(
            _executar(
                ("update nfe_manifestacoes set proc_evento = '<p/>'", ()),
                (
                    "insert into pedidos_evento_recebido (id, tenant_id, documento_recebido_id, tipo, idempotencia, "
                    "hash_pedido, detalhe, estado, evento_id) "
                    "values ($1, $2, $3, 'desacordo', 'pedido-0082', 'h', '<d/>', 'registrado', $1)",
                    (EVENTO, TENANT, DOCUMENTO),
                ),
            )
        )
        _recusa("0081")
        assert _tem_tabela()
        _rodar(_executar(("delete from pedidos_evento_recebido", ())))
        assert _tem_o_instante_do_envio()
        assert _alembic("downgrade", "0081").returncode == 0
        assert not _tem_tabela() and not _tem_o_instante_do_envio()
        assert _rodar(_valor("select count(*) from eventos_recebido")) == 2
        _recusa(ANTERIOR)
        assert _tem_coluna()
        # Tentativa sem desfecho também prende a descida: pode já estar registrada no autorizador.
        _rodar(_executar(("update nfe_manifestacoes set proc_evento = null, cstat = null", ())))
        _recusa(ANTERIOR)
        _rodar(_executar(("update nfe_manifestacoes set cstat = '135'", ())))
        assert _alembic("downgrade", ANTERIOR).returncode == 0
        assert not _tem_coluna()
        assert _manifestacao() == antes
        assert _alembic("upgrade", "head").returncode == 0
        assert _tem_coluna() and _tem_tabela() and _tem_o_instante_do_envio()
    finally:
        _rodar(_executar(("delete from tenants where id = $1", (TENANT,))))
