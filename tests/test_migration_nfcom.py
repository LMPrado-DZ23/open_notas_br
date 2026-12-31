"""Migration 0049 (NFCom): CHECK de modelo com 62 e `numeracao_identidade`, que recebe também o contador da NF3e.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. O que se prova:

1. depois do upgrade o modelo 62 entra no catálogo e a tabela nova existe;
2. o downgrade **recusa** com número reservado da NFCom ou endpoint de modelo 62 no catálogo (dado operacional, como a
   0047), e não desfaz nada;
3. sem esses dados, desce (CHECK como antes, protocolo de 16 posições da 0050 mantido) e sobe de novo, e a sequência da
   NF3e vai e volta entre as duas tabelas sem perder número;
4. o CHECK de modelo é **lido do banco**: o que outra migration acrescentou (o '66' da NF3e) sobrevive à subida e
   à descida da 0049, em qualquer ordem.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import uuid

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000004901")


def _anterior_a_0049() -> str:
    """`down_revision` lido do arquivo: o teste acompanha a renumeração na integração."""
    caminho = RAIZ / "alembic" / "versions" / "0049_nfcom.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0049", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    assert modulo.revision == "0049"
    return str(modulo.down_revision)


async def _sql(*comandos: str) -> object:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        resultado = None
        for comando in comandos:
            resultado = await conexao.fetchval(comando)
        return resultado
    finally:
        await conexao.close()


async def _aceita_endpoint_62() -> bool:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        transacao = conexao.transaction()
        await transacao.start()
        try:
            await conexao.execute(
                "insert into webservices_sefaz (uf, ambiente, servico, url, versao_soap, fonte_url, modelo) "
                "values ('RS', '2', 'NFComRecepcao', 'https://exemplo.invalido/nfcom', '1.2', "
                "'https://exemplo.invalido/fonte', '62')"
            )
        except asyncpg.CheckViolationError:
            return False
        finally:
            await transacao.rollback()
        return True
    finally:
        await conexao.close()


def _semear_tenant() -> None:
    _rodar(
        _sql(
            f"insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) values ('{TENANT}', "
            "'mig-0049', 'Migração 0049', 'mig0049', 'h-0049') on conflict (id) do nothing"
        )
    )


def _limpar() -> None:
    _rodar(
        _sql(
            f"delete from tenants where id = '{TENANT}'",
            "delete from webservices_sefaz where url = 'https://exemplo.invalido/nfcom-gravado'",
        )
    )


def _tamanho_do_protocolo() -> object:
    return _rodar(
        _sql(
            "select character_maximum_length from information_schema.columns "
            "where table_name = 'nfe_eventos' and column_name = 'protocolo_evento'"
        )
    )


def _tabela_existe() -> object:
    return _rodar(
        _sql(
            "select count(*) from information_schema.tables where table_name = 'numeracao_identidade'"
        )
    )


def _preparar() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr


async def _recusa_reserva(cnpj: str, modelo: int) -> bool:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        await conexao.execute(
            "insert into numeracao_identidade (id, tenant_id, cnpj_emitente, modelo, serie, ambiente) "
            f"values ('{uuid.uuid4()}', '{TENANT}', '{cnpj}', {modelo}, 1, '2')"
        )
    except asyncpg.CheckViolationError:
        return True
    else:
        await conexao.execute("delete from numeracao_identidade")
        return False
    finally:
        await conexao.close()


def test_checks_da_numeracao_por_identidade_tem_o_nome_do_modelo_e_restringem() -> None:
    """`alembic check` não compara CHECK: o nome no banco precisa ser o que a convenção dá ao modelo ORM."""
    from app.db.models import NumeracaoIdentidade
    from sqlalchemy import CheckConstraint

    _preparar()
    assert _alembic("upgrade", "head").returncode == 0
    tabela = NumeracaoIdentidade.__table__
    do_modelo = {str(r.name) for r in tabela.constraints if isinstance(r, CheckConstraint)}
    no_banco = _rodar(
        _sql(
            "select string_agg(conname, ',' order by conname) from pg_constraint "
            "where conrelid = 'numeracao_identidade'::regclass and contype = 'c'"
        )
    )
    assert set(str(no_banco).split(",")) == {
        "ck_numeracao_identidade_ambiente",
        "ck_numeracao_identidade_cnpj_emitente",
        "ck_numeracao_identidade_modelo",
    }
    assert do_modelo == set(str(no_banco).split(","))

    _limpar()
    _semear_tenant()
    try:
        # TCnpj (tiposGeralNFCom_v1.00.xsd): 12 alfanuméricos maiúsculos e 2 dígitos. 64 (GTV-e) não tem motor nem contador.
        assert _rodar(_recusa_reserva("11222333000181", 64)) is True
        assert _rodar(_recusa_reserva("1122233300018", 62)) is True
        assert _rodar(_recusa_reserva("ab222333000181", 62)) is True
        assert _rodar(_recusa_reserva("AB222333000181", 62)) is False
        assert _rodar(_recusa_reserva("11222333000181", 66)) is False
    finally:
        _limpar()


def test_migration_0049_e_reversivel_e_nao_desce_com_dado_da_nfcom() -> None:
    _preparar()
    anterior = _anterior_a_0049()
    assert _alembic("upgrade", "head").returncode == 0
    _limpar()
    try:
        assert _rodar(_aceita_endpoint_62()) is True
        # 17 é o tamanho da 0089, que está na cabeça.
        assert _tamanho_do_protocolo() == 17 and _tabela_existe() == 1

        _semear_tenant()
        _rodar(
            _sql(
                "insert into numeracao_identidade (id, tenant_id, cnpj_emitente, modelo, serie, ambiente) "
                f"values ('{uuid.uuid4()}', '{TENANT}', '11222333000181', 62, 1, '2')"
            )
        )
        recusada = _alembic("downgrade", anterior)
        assert recusada.returncode != 0
        assert "downgrade da 0049 recusado" in recusada.stderr
        assert _tabela_existe() == 1, "downgrade recusado não pode desfazer nada"

        _rodar(_sql("delete from numeracao_identidade"))
        _rodar(
            _sql(
                "insert into webservices_sefaz (uf, ambiente, servico, url, versao_soap, fonte_url, modelo) "
                "values ('RS', '2', 'NFComRecepcao', 'https://exemplo.invalido/nfcom-gravado', '1.2', "
                "'https://exemplo.invalido/fonte', '62')",
            )
        )
        com_endpoint = _alembic("downgrade", anterior)
        assert com_endpoint.returncode != 0
        assert "endpoint de modelo 62 (1)" in com_endpoint.stderr
        assert _rodar(_sql("select count(*) from webservices_sefaz where modelo = '62'")) == 1

        _rodar(_sql("delete from webservices_sefaz where modelo = '62'"))
        _rodar(
            _sql(
                "insert into numeracao_identidade (id, tenant_id, cnpj_emitente, modelo, serie, ambiente, "
                f"proximo_numero) values ('{uuid.uuid4()}', '{TENANT}', '11222333000181', 66, 3, '2', 42)"
            )
        )
        descida = _alembic("downgrade", anterior)
        assert descida.returncode == 0, descida.stderr
        assert _rodar(_aceita_endpoint_62()) is False
        assert _tamanho_do_protocolo() == 16 and _tabela_existe() == 0
        da_nf3e = "select cnpj || ' ' || serie || ' ' || tp_amb || ' ' || proximo_numero from numeracao_nf3e"
        assert _rodar(_sql(da_nf3e)) == "11222333000181 3 2 42"

        subida = _alembic("upgrade", "0049")
        assert subida.returncode == 0, subida.stderr
        assert _rodar(
            _sql(
                "select cnpj_emitente || ' ' || modelo || ' ' || serie || ' ' || ambiente || ' ' || "
                "proximo_numero from numeracao_identidade"
            )
        ) == ("11222333000181 66 3 2 42")
        assert _rodar(_sql("select to_regclass('numeracao_nf3e')::text")) is None
    finally:
        _limpar()
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
    assert _rodar(_aceita_endpoint_62()) is True


def _check_de_modelo() -> str:
    return str(
        _rodar(
            _sql(
                "select pg_get_constraintdef(oid) from pg_constraint "
                "where conrelid = 'webservices_sefaz'::regclass and conname like '%ck_webservices_sefaz_modelo'"
            )
        )
    )


#: Nome no banco: a convenção do metadata prefixa o nome dado às operações (o mesmo que `drop_constraint` calcula).
NOME_CHECK = "ck_webservices_sefaz_ck_webservices_sefaz_modelo"


def _trocar_check(lista: str) -> None:
    _rodar(
        _sql(
            f"alter table webservices_sefaz drop constraint {NOME_CHECK}",
            f"alter table webservices_sefaz add constraint {NOME_CHECK} check (modelo in ({lista}))",
        )
    )


def test_check_de_modelo_e_lido_do_banco_e_so_ganha_e_perde_o_62() -> None:
    _preparar()
    anterior = _anterior_a_0049()
    assert _alembic("upgrade", "head").returncode == 0
    assert _alembic("downgrade", anterior).returncode == 0
    try:
        # Outra migration (a 0050 da NF3e) pôs o '66' antes desta.
        _trocar_check("'55','65','57','58','67','66'")
        subida = _alembic("upgrade", "0049")
        assert subida.returncode == 0, subida.stderr
        assert "'66'" in _check_de_modelo() and "'62'" in _check_de_modelo()

        descida = _alembic("downgrade", anterior)
        assert descida.returncode == 0, descida.stderr
        assert "'66'" in _check_de_modelo() and "'62'" not in _check_de_modelo()
    finally:
        _trocar_check("'55','65','57','58','67','66'")
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
