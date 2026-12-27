"""Migration 0050 (NF3e): upgrade e downgrade provados no banco dedicado (`notasbr_migracoes`).

1. a subida cria `numeracao_nf3e` (que a 0049 leva para `numeracao_identidade`), aceita `modelo='66'` em `webservices_sefaz` e amplia
   `nfe_eventos.protocolo_evento` para 16 posições;
2. a descida sem dado de NF3e desfaz tudo (e apaga as linhas de endpoint do modelo 66, que o CHECK antigo
   não aceita);
3. com numeração de NF3e gravada, ou com protocolo de evento de 16 posições, a descida recusa e não desfaz nada;
4. o CHECK de modelo é lido do banco: um modelo que outra migration acrescentou (o '62' da NFCom, em paralelo)
   continua aceito depois da subida e da descida da 0050, que só põe e tira o '66'.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import uuid

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000005001")
DOCUMENTO = uuid.UUID("00000000-0000-0000-0000-000000005002")


def _anterior_a_0050() -> str:
    """`down_revision` lido do arquivo: o teste acompanha a renumeração na integração."""
    caminho = RAIZ / "alembic" / "versions" / "0050_nf3e.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0050", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    assert modulo.revision == "0050"
    return str(modulo.down_revision)


async def _sql(comando: str, *args: object) -> object:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return await conexao.fetchval(comando, *args)
    finally:
        await conexao.close()


async def _estado() -> dict[str, object]:
    return {
        "tabela": await _sql(
            "select count(*) from pg_constraint where conname in "
            "('ck_numeracao_nf3e_tp_amb', 'ck_numeracao_nf3e_serie', 'uq_numeracao_nf3e_identidade', "
            "'ck_numeracao_identidade_modelo')"
        ),
        "check": await _sql(
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conname like '%ck_webservices_sefaz_modelo'"
        ),
        "protocolo": await _sql(
            "select character_maximum_length from information_schema.columns "
            "where table_name = 'nfe_eventos' and column_name = 'protocolo_evento'"
        ),
    }


async def _check_com(*modelos: str) -> None:
    """Simula outra migration que mexeu no CHECK (como a da NFCom faz com o '62')."""
    nome = await _sql(
        "select conname from pg_constraint where conname like '%ck_webservices_sefaz_modelo'"
    )
    lista = ",".join(f"'{modelo}'" for modelo in modelos)
    await _sql(f"alter table webservices_sefaz drop constraint {nome}")
    await _sql(f"alter table webservices_sefaz add constraint {nome} check (modelo in ({lista}))")


async def _modelos() -> list[str]:
    import re

    return re.findall(r"'([0-9]{2})'", str((await _estado())["check"]))


async def _semear_tenant() -> None:
    await _sql(
        "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
        "values ($1, 'mig-0050', 'Migração 0050', 'mig0050', 'h-0050') on conflict (id) do nothing",
        TENANT,
    )


async def _limpar() -> None:
    await _sql("delete from tenants where id = $1", TENANT)
    await _sql("delete from webservices_sefaz where fonte_url = 'https://mig-0050.invalido/'")


async def _endpoint_66() -> None:
    await _sql(
        "insert into webservices_sefaz (uf, ambiente, servico, url, versao_soap, fonte_url, modelo) "
        "values ('RS', '2', 'NF3eConsulta', 'https://nf3e.invalido/ws', '1.2', "
        "'https://mig-0050.invalido/', '66')"
    )


async def _numeracao() -> None:
    await _sql(
        "insert into numeracao_identidade (id, tenant_id, cnpj_emitente, modelo, serie, ambiente, proximo_numero) "
        "values ($1, $2, '11222333000181', 66, 1, '2', 5)",
        uuid.uuid4(),
        TENANT,
    )


async def _evento_16() -> None:
    await _sql(
        "insert into fiscal_documents (id, tenant_id, tipo_documento, ambiente) "
        "values ($1, $2, 'nf3e', 'homologacao')",
        DOCUMENTO,
        TENANT,
    )
    await _sql(
        "insert into nfe_eventos (id, tenant_id, fiscal_document_id, tipo_evento, sequencia, protocolo_evento) "
        "values ($1, $2, $3, '110111', 1, '1432600000000099')",
        uuid.uuid4(),
        TENANT,
        DOCUMENTO,
    )


def test_migration_0050_sobe_desce_e_recusa_perder_dado() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    anterior = _anterior_a_0050()
    assert _alembic("upgrade", "head").returncode == 0
    _rodar(_limpar())
    try:
        topo = _rodar(_estado())
        # No topo o contador já está em `numeracao_identidade` (0049): a tabela da 0050 só existe entre as duas.
        assert topo["tabela"] == 1 and "'66'" in str(topo["check"]) and topo["protocolo"] == 17

        _rodar(_semear_tenant())
        _rodar(_endpoint_66())
        _rodar(_numeracao())
        recusada = _alembic("downgrade", anterior)
        assert recusada.returncode != 0 and "numeração de NF3e gravada" in recusada.stderr
        assert _rodar(_estado()) == topo, "downgrade recusado não pode desfazer nada"

        _rodar(_sql("delete from numeracao_identidade"))
        _rodar(_evento_16())
        recusada = _alembic("downgrade", anterior)
        assert recusada.returncode != 0 and "16 posições" in recusada.stderr
        assert _rodar(_estado()) == topo

        _rodar(_sql("delete from fiscal_documents where id = $1", DOCUMENTO))
        descida = _alembic("downgrade", anterior)
        assert descida.returncode == 0, descida.stderr
        baixo = _rodar(_estado())
        assert (
            baixo["tabela"] == 0 and "'66'" not in str(baixo["check"]) and baixo["protocolo"] == 15
        )
        assert _rodar(_sql("select count(*) from webservices_sefaz where modelo = '66'")) == 0

        # Outra migration (a da NFCom) já pôs o '62': a 0050 acrescenta o '66' sem perder o '62', e desce
        # tirando só o '66'.
        _rodar(_check_com("55", "65", "57", "58", "67", "62"))
        assert _alembic("upgrade", "0050").returncode == 0
        assert _rodar(_modelos()) == ["55", "65", "57", "58", "67", "62", "66"]
        assert _alembic("downgrade", anterior).returncode == 0
        assert _rodar(_modelos()) == ["55", "65", "57", "58", "67", "62"]
        _rodar(_check_com("55", "65", "57", "58", "67"))
    finally:
        _rodar(_limpar())
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
    # A 0089 alarga de novo, para o protocolo da NF-e e da NFC-e.
    assert _rodar(_estado())["protocolo"] == 17
