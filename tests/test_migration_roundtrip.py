"""Toda migration nova tem de ser reversível — e provada, não declarada.

Regra do projeto: `upgrade → downgrade → upgrade` no banco dedicado (`notasbr_migracoes`), porque a suíte
usa `notasbr_test` e o apaga a cada execução. Aqui o alvo é a migration `0016` (numeração de NF-e): depois do
downgrade a tabela **não** pode existir, e depois do upgrade de novo ela volta.

Sem este teste, um `downgrade()` errado (esquecer um índice, dropar na ordem errada) só apareceria no dia em
que alguém precisasse reverter em produção.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
import pytest

from tests import suporte

RAIZ = Path(__file__).resolve().parent.parent
TABELA = "numeracao_nfe"
BANCO = suporte.nome_banco_migracoes()


def _dsn_administrativo() -> str:
    bruto = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or ""
    if not bruto:
        pytest.fail("defina TEST_DATABASE_URL ou DATABASE_URL para o teste de migrations")
    base = bruto.partition("?")[0]
    return base.rsplit("/", 1)[0] + "/postgres"


def _url_banco_dedicado() -> str:
    bruto = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or ""
    base = bruto.partition("?")[0]
    return base.rsplit("/", 1)[0] + f"/{BANCO}"


def _alembic(*args: str) -> subprocess.CompletedProcess[str]:
    ambiente = {
        **os.environ,
        "DATABASE_URL": _url_banco_dedicado(),
        "ENVIRONMENT": "test",
        "MASTER_ENCRYPTION_KEY": "",
        "LOG_LEVEL": "WARNING",
    }
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=RAIZ,
        env=ambiente,
        capture_output=True,
        text=True,
        timeout=180,
    )


async def _tabela_existe() -> bool:
    conexao = await asyncpg.connect(_dsn_administrativo().replace("+asyncpg", ""))
    try:
        banco = await conexao.fetchval("select 1 from pg_database where datname = $1", BANCO)
        if not banco:
            return False
    finally:
        await conexao.close()

    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return bool(
            await conexao.fetchval(
                "select 1 from information_schema.tables where table_name = $1", TABELA
            )
        )
    finally:
        await conexao.close()


def test_migration_0016_e_reversivel() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert _rodar(_tabela_existe()) is True, "após upgrade a tabela numeracao_nfe tem de existir"

    descida = _alembic("downgrade", "0015")
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_tabela_existe()) is False, "downgrade deixou a tabela numeracao_nfe para trás"

    subida_de_novo = _alembic("upgrade", "head")
    assert subida_de_novo.returncode == 0, subida_de_novo.stderr
    assert _rodar(_tabela_existe()) is True, "segundo upgrade não recriou a tabela"


def _rodar(coro):
    import asyncio

    return asyncio.run(coro)


async def _insere_endpoint_67() -> bool:
    """Tenta gravar uma linha de modelo 67; devolve se o CHECK aceitou. Não deixa a linha para trás."""
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        transacao = conexao.transaction()
        await transacao.start()
        try:
            await conexao.execute(
                "insert into webservices_sefaz (uf, ambiente, servico, url, versao_soap, fonte_url, "
                "modelo) values ('GO', '2', 'CTeRecepcaoOS', 'https://exemplo.invalido/os', '1.2', "
                "'https://exemplo.invalido/fonte', '67')"
            )
        except asyncpg.CheckViolationError:
            return False
        finally:
            await transacao.rollback()
        return True
    finally:
        await conexao.close()


def test_migration_0035_e_reversivel() -> None:
    """0035 amplia o CHECK de modelo para 67; o downgrade volta a recusar 67."""
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert _rodar(_insere_endpoint_67()) is True, "após a 0035 o modelo 67 tem de ser aceito"

    descida = _alembic("downgrade", "0034")
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_insere_endpoint_67()) is False, "downgrade da 0035 deixou o 67 aceito"

    subida_de_novo = _alembic("upgrade", "head")
    assert subida_de_novo.returncode == 0, subida_de_novo.stderr
    assert _rodar(_insere_endpoint_67()) is True, "segundo upgrade não restaurou o CHECK ampliado"


_TENANT_0036 = "00000000-0000-0000-0000-000000000036"
_DOCUMENTOS_0036 = {
    # id do documento -> (tipo, cstat do encerramento) — só MDF-e com encerramento aceito ganha a data.
    "00000000-0000-0000-0000-0000000036a1": ("mdfe", "135"),
    "00000000-0000-0000-0000-0000000036a2": ("mdfe", "631"),
    "00000000-0000-0000-0000-0000000036a3": ("mdfe", "609"),
    "00000000-0000-0000-0000-0000000036a4": ("cte", "135"),
}


_DOCUMENTO_DOIS_ENCERRAMENTOS = "00000000-0000-0000-0000-0000000036a5"
_ATUALIZADO_ANTES = datetime(2026, 1, 1, tzinfo=UTC)


def _anterior_a_0036() -> str:
    """`down_revision` da 0036, lido do próprio arquivo: o teste acompanha a renumeração do encadeamento."""
    import importlib.util

    caminho = RAIZ / "alembic" / "versions" / "0036_mdfe_encerrado_e_distribuicao_dfe.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0036", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    assert modulo.revision == "0036"
    return str(modulo.down_revision)


async def _semear_0036() -> None:
    """MDF-e com encerramento aceito, duplicado (631), rejeitado, e um CT-e com o mesmo código de evento."""
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        # O banco dedicado sobrevive entre execuções: a semente da rodada anterior sai antes.
        tenant = uuid.UUID(_TENANT_0036)
        await conexao.execute("delete from nfe_eventos where tenant_id = $1", tenant)
        await conexao.execute("delete from fiscal_documents where tenant_id = $1", tenant)
        await conexao.execute("delete from tenants where id = $1", tenant)
        await conexao.execute(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            "values ($1, 'mig-0036', 'Migração 0036', 'mig0036', 'x')",
            uuid.UUID(_TENANT_0036),
        )
        for numero, (documento_id, (tipo, cstat)) in enumerate(_DOCUMENTOS_0036.items(), start=1):
            await conexao.execute(
                "insert into fiscal_documents (id, tenant_id, tipo_documento, chave) values ($1, $2, $3, $4)",
                uuid.UUID(documento_id),
                uuid.UUID(_TENANT_0036),
                tipo,
                f"{numero:044d}",
            )
            await conexao.execute(
                "insert into nfe_eventos (id, tenant_id, fiscal_document_id, tipo_evento, sequencia, cstat, "
                "created_at) values ($1, $2, $3, '110112', 1, $4, '2026-12-03T10:00:00-03:00')",
                uuid.uuid4(),
                uuid.UUID(_TENANT_0036),
                uuid.UUID(documento_id),
                cstat,
            )
        # Dois encerramentos aceitos no mesmo MDF-e (o 631 gravado em sequência posterior, mas o 135 é o mais
        # antigo): a data tem de ser a do primeiro aceito, sempre — não a de uma linha qualquer do JOIN.
        await conexao.execute(
            "insert into fiscal_documents (id, tenant_id, tipo_documento, chave) values ($1, $2, 'mdfe', $3)",
            uuid.UUID(_DOCUMENTO_DOIS_ENCERRAMENTOS),
            uuid.UUID(_TENANT_0036),
            f"{99:044d}",
        )
        for sequencia, cstat, quando in (
            (1, "631", datetime(2026, 12, 4, 12, 0, tzinfo=UTC)),
            (2, "135", datetime(2026, 12, 3, 11, 0, tzinfo=UTC)),
        ):
            await conexao.execute(
                "insert into nfe_eventos (id, tenant_id, fiscal_document_id, tipo_evento, sequencia, cstat, "
                "created_at) values ($1, $2, $3, '110112', $4, $5, $6)",
                uuid.uuid4(),
                uuid.UUID(_TENANT_0036),
                uuid.UUID(_DOCUMENTO_DOIS_ENCERRAMENTOS),
                sequencia,
                cstat,
                quando,
            )
        await conexao.execute(
            "update fiscal_documents set updated_at = $2 where tenant_id = $1",
            uuid.UUID(_TENANT_0036),
            _ATUALIZADO_ANTES,
        )
    finally:
        await conexao.close()


async def _datas_0036() -> dict[str, tuple[object, object]]:
    """(encerrado_em, updated_at) de cada documento semeado."""
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return {
            str(linha["id"]): (linha["encerrado_em"], linha["updated_at"])
            for linha in await conexao.fetch(
                "select id, encerrado_em, updated_at from fiscal_documents where tenant_id = $1",
                uuid.UUID(_TENANT_0036),
            )
        }
    finally:
        await conexao.close()


async def _estado_0036() -> dict[str, object]:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        tabelas = {
            linha["table_name"]
            for linha in await conexao.fetch(
                "select table_name from information_schema.tables where table_name like 'dfe_distribuicao_%'"
            )
        }
        tem_coluna = bool(
            await conexao.fetchval(
                "select 1 from information_schema.columns where table_name = 'fiscal_documents' "
                "and column_name = 'encerrado_em'"
            )
        )
        encerrados: dict[str, bool] = {}
        if tem_coluna:
            for linha in await conexao.fetch(
                "select id, encerrado_em from fiscal_documents where tenant_id = $1",
                uuid.UUID(_TENANT_0036),
            ):
                encerrados[str(linha["id"])] = linha["encerrado_em"] is not None
        return {"tabelas": tabelas, "coluna": tem_coluna, "encerrados": encerrados}
    finally:
        await conexao.close()


def test_migration_0036_e_reversivel_e_marca_encerrados_existentes() -> None:
    """0036: `encerrado_em` (com a data dos encerramentos já aceitos) e as tabelas de distribuição DF-e."""
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr

    # Chega à revisão anterior vindo de qualquer ponto: sobe tudo e desce uma (o banco dedicado não é zerado).
    no_topo = _alembic("upgrade", "head")
    assert no_topo.returncode == 0, no_topo.stderr
    anterior = _anterior_a_0036()
    ate_anterior = _alembic("downgrade", anterior)
    assert ate_anterior.returncode == 0, ate_anterior.stderr
    _rodar(_semear_0036())

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    estado = _rodar(_estado_0036())
    assert estado["tabelas"] == {"dfe_distribuicao_controle", "dfe_distribuicao_documentos"}
    assert estado["encerrados"] == {
        "00000000-0000-0000-0000-0000000036a1": True,
        "00000000-0000-0000-0000-0000000036a2": True,
        "00000000-0000-0000-0000-0000000036a3": False,
        "00000000-0000-0000-0000-0000000036a4": False,
        _DOCUMENTO_DOIS_ENCERRAMENTOS: True,
    }
    datas = _rodar(_datas_0036())
    # O primeiro encerramento aceito, não o último gravado: 2026-12-03 08:00 -03:00.
    assert datas[_DOCUMENTO_DOIS_ENCERRAMENTOS][0] == datetime(2026, 12, 3, 11, 0, tzinfo=UTC)
    # Linha marcada é linha atualizada (`updated_at = now()`, como o ORM faz); as outras não mudam.
    for documento, (encerrado_em, atualizado_em) in datas.items():
        if encerrado_em is None:
            assert atualizado_em == _ATUALIZADO_ANTES, documento
        else:
            assert atualizado_em > _ATUALIZADO_ANTES, documento

    descida = _alembic("downgrade", anterior)
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_estado_0036()) == {"tabelas": set(), "coluna": False, "encerrados": {}}

    subida_de_novo = _alembic("upgrade", "head")
    assert subida_de_novo.returncode == 0, subida_de_novo.stderr
    assert _rodar(_estado_0036())["coluna"] is True


async def _sql(*comandos: str):
    """Executa os comandos no banco dedicado e devolve o resultado do último (`fetchval`)."""
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        for comando in comandos[:-1]:
            await conexao.execute(comando)
        return await conexao.fetchval(comandos[-1])
    finally:
        await conexao.close()


def _preparar_banco() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr


_TENANT = (
    "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) values "
    "('{id}', 'mig-{id}', 'Migracao', 'pref', md5('{id}'))"
)


def _existe(tabela: str, coluna: str | None = None) -> str:
    if coluna is None:
        return f"select count(*) from information_schema.tables where table_name = '{tabela}'"
    return (
        "select count(*) from information_schema.columns "
        f"where table_name = '{tabela}' and column_name = '{coluna}'"
    )


def test_migration_0037_e_reversivel_com_dados() -> None:
    """0037 cria `inutilizacoes_v2`; o downgrade a remove mesmo com linha gravada, e o upgrade a recria."""
    _preparar_banco()
    assert _alembic("upgrade", "head").returncode == 0
    tenant = uuid.uuid4()
    gravadas = _rodar(
        _sql(
            _TENANT.format(id=tenant),
            "insert into inutilizacoes_v2 (id, tenant_id, modelo, referencia, hash_pedido, ambiente, "
            f"estado) values ('{uuid.uuid4()}', '{tenant}', 'nfe', 'ref0037', '{'0' * 64}', "
            "'simulacao', 'homologada')",
            "select count(*) from inutilizacoes_v2",
        )
    )
    assert gravadas == 1

    descida = _alembic("downgrade", "0036")
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_sql(_existe("inutilizacoes_v2"))) == 0, "downgrade deixou inutilizacoes_v2"

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert _rodar(_sql(_existe("inutilizacoes_v2"))) == 1, "segundo upgrade não recriou a tabela"


def test_migration_0080_e_reversivel_e_nao_toca_o_que_ja_existia() -> None:
    """0080 só cria `credenciais_transportador`: o dado anterior fica, com a tabela cheia ou depois do downgrade."""
    _preparar_banco()
    # O banco de migrações chega aqui na cabeça, deixado pelo teste anterior.
    assert _alembic("upgrade", "head").returncode == 0
    assert _alembic("downgrade", "0088").returncode == 0
    tenant = uuid.uuid4()
    csc = (
        "insert into credenciais_nfce (id, tenant_id, uf, ambiente, id_token, csc_selado) "
        f"values ('{uuid.uuid4()}', '{tenant}', 'GO', '2', '1', '\\x00'::bytea)"
    )
    contar_csc = f"select count(*) from credenciais_nfce where tenant_id = '{tenant}'"
    assert _rodar(_sql(_TENANT.format(id=tenant), csc, contar_csc)) == 1
    assert _rodar(_sql(_existe("credenciais_transportador"))) == 0

    assert _alembic("upgrade", "0080").returncode == 0
    gravar = (
        "insert into credenciais_transportador (id, tenant_id, cnpj, tipo, numero_selado) "
        f"values (gen_random_uuid(), '{tenant}', '11222333000181', 'rntrc', '\\x00'::bytea)"
    )
    assert _rodar(_sql(gravar, "select count(*) from credenciais_transportador")) == 1
    assert _rodar(_sql(contar_csc)) == 1

    descida = _alembic("downgrade", "0088")
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_sql(_existe("credenciais_transportador"))) == 0
    assert _rodar(_sql(contar_csc)) == 1

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert _rodar(_sql(_existe("credenciais_transportador"))) == 1
    assert _rodar(_sql(f"delete from tenants where id = '{tenant}'", contar_csc)) == 0


def test_migration_0038_e_reversivel_com_dados() -> None:
    """0038 cria `credenciais_nfce` e `tenants.producao_modelos`; o downgrade tira os dois com dados gravados."""
    _preparar_banco()
    assert _alembic("upgrade", "head").returncode == 0
    tenant = uuid.uuid4()
    gravadas = _rodar(
        _sql(
            _TENANT.format(id=tenant),
            f"update tenants set producao_modelos = '[\"nfe\"]', "
            "webhook_secret_anterior_selado = '\\x01'::bytea, "
            f"webhook_secret_rotacionado_em = now() where id = '{tenant}'",
            "insert into credenciais_nfce (id, tenant_id, uf, ambiente, id_token, csc_selado) "
            f"values ('{uuid.uuid4()}', '{tenant}', 'GO', '2', '1', '\\x00'::bytea)",
            "select count(*) from credenciais_nfce",
        )
    )
    assert gravadas == 1

    descida = _alembic("downgrade", "0037")
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_sql(_existe("credenciais_nfce"))) == 0
    assert _rodar(_sql(_existe("tenants", "producao_modelos"))) == 0
    assert _rodar(_sql(_existe("tenants", "webhook_secret_anterior_selado"))) == 0
    assert _rodar(_sql(_existe("tenants", "webhook_secret_rotacionado_em"))) == 0
    # A 0037 continua lá: o downgrade da 0038 não desfaz a anterior.
    assert _rodar(_sql(_existe("inutilizacoes_v2"))) == 1

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert _rodar(_sql(_existe("credenciais_nfce"))) == 1
    assert _rodar(_sql(_existe("tenants", "producao_modelos"))) == 1
    assert _rodar(_sql(_existe("tenants", "webhook_secret_rotacionado_em"))) == 1


_TRIBUTOS_ACEITA_NULO = (
    "select is_nullable from information_schema.columns "
    "where table_name = 'tax_assessments' and column_name = 'total_tributos'"
)
# Com default 0 no banco, o ORM omite o `None` no INSERT e a pendente ganharia o zero falso.
_TRIBUTOS_DEFAULT = (
    "select column_default from information_schema.columns "
    "where table_name = 'tax_assessments' and column_name = 'total_tributos'"
)
_CHECK_PENDENTE = (
    "select count(*) from pg_constraint "
    "where conname = 'ck_tax_assessments_total_tributos_pendente'"
)


def _apuracao_sql(tenant: uuid.UUID, competencia: str, status: str, total: str) -> str:
    # `total_iss` explícito: desde a 0040 ele não tem default no banco (ISS nulo só em pendente).
    return (
        "insert into tax_assessments (id, tenant_id, competencia, status, total_iss, total_tributos) "
        f"values ('{uuid.uuid4()}', '{tenant}', '{competencia}', '{status}', 0, {total})"
    )


async def _recusa_check(comando: str) -> bool:
    """Roda o comando numa transação desfeita; devolve se o CHECK recusou."""
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        transacao = conexao.transaction()
        await transacao.start()
        try:
            await conexao.execute(comando)
        except asyncpg.CheckViolationError:
            return True
        finally:
            await transacao.rollback()
        return False
    finally:
        await conexao.close()


def test_migration_0039_e_reversivel_e_nao_desce_com_pendente() -> None:
    """0039: `total_tributos` nulo só na apuração pendente; o downgrade não inventa zero para ela."""
    _preparar_banco()
    assert _alembic("upgrade", "head").returncode == 0
    assert _rodar(_sql(_TRIBUTOS_ACEITA_NULO)) == "YES"
    assert _rodar(_sql(_TRIBUTOS_DEFAULT)) is None
    assert _rodar(_sql(_CHECK_PENDENTE)) == 1

    tenant = uuid.uuid4()
    _rodar(
        _sql(
            _TENANT.format(id=tenant),
            _apuracao_sql(tenant, "2027-01", "pending", "null"),
            "select count(*) from tax_assessments where status = 'pending'",
        )
    )
    # O CHECK amarra os dois lados: pendente sem total, e só pendente sem total.
    assert _rodar(_recusa_check(_apuracao_sql(tenant, "2027-02", "closed", "null"))) is True
    assert _rodar(_recusa_check(_apuracao_sql(tenant, "2027-03", "pending", "0"))) is True
    assert _rodar(_recusa_check(_apuracao_sql(tenant, "2026-11", "closed", "1.44"))) is False

    recusada = _alembic("downgrade", "0038")
    assert recusada.returncode != 0, "downgrade com apuração pendente tem de recusar"
    assert "pendente" in recusada.stderr
    assert _rodar(_sql(_TRIBUTOS_ACEITA_NULO)) == "YES", "a recusa não pode deixar meia migration"

    _rodar(_sql(f"delete from tax_assessments where tenant_id = '{tenant}'", "select 1"))
    descida = _alembic("downgrade", "0038")
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_sql(_TRIBUTOS_ACEITA_NULO)) == "NO"
    assert _rodar(_sql(_TRIBUTOS_DEFAULT)) == "0"
    assert _rodar(_sql(_CHECK_PENDENTE)) == 0

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert _rodar(_sql(_TRIBUTOS_ACEITA_NULO)) == "YES"
    assert _rodar(_sql(_CHECK_PENDENTE)) == 1


_ISS_ACEITA_NULO = _TRIBUTOS_ACEITA_NULO.replace("total_tributos", "total_iss")
_ISS_DEFAULT = _TRIBUTOS_DEFAULT.replace("total_tributos", "total_iss")
_CHECK_ISS = (
    "select count(*) from pg_constraint where conname = 'ck_tax_assessments_total_iss_pendente'"
)


def _aliquota_sql(tenant: uuid.UUID, ano: int, cbs: str, ibs: str, fonte: str) -> str:
    return (
        "insert into tenant_aliquotas_ibscbs (id, tenant_id, ano, aliquota_cbs, aliquota_ibs, "
        f"fonte_ato, informado_por) values ('{uuid.uuid4()}', '{tenant}', {ano}, {cbs}, {ibs}, "
        f"'{fonte}', 'pref')"
    )


async def _recusa(comando: str, erro: type[Exception]) -> bool:
    """Roda o comando numa transação desfeita; devolve se o banco recusou com o erro esperado."""
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        transacao = conexao.transaction()
        await transacao.start()
        try:
            await conexao.execute(comando)
        except erro:
            return True
        finally:
            await transacao.rollback()
        return False
    finally:
        await conexao.close()


def test_migration_0040_e_reversivel_e_nao_desce_com_iss_indeterminado() -> None:
    """0040: alíquotas informadas por `(tenant, ano)` com faixa e fonte; ISS nulo só em apuração pendente."""
    _preparar_banco()
    assert _alembic("upgrade", "head").returncode == 0
    assert _rodar(_sql(_existe("tenant_aliquotas_ibscbs"))) == 1
    assert _rodar(_sql(_ISS_ACEITA_NULO)) == "YES"
    assert _rodar(_sql(_ISS_DEFAULT)) is None
    assert _rodar(_sql(_CHECK_ISS)) == 1

    tenant = uuid.uuid4()
    _rodar(
        _sql(
            _TENANT.format(id=tenant),
            _aliquota_sql(tenant, 2027, "0.0880", "0.0010", "LC 214/2025, art. 294, III, a"),
            "select count(*) from tenant_aliquotas_ibscbs",
        )
    )
    checagem = asyncpg.CheckViolationError
    # Alíquota é fração 0..1; fonte é obrigatória e não pode ser só espaço; um registro por ano.
    assert _rodar(_recusa(_aliquota_sql(tenant, 2028, "1.5", "0.001", "ato"), checagem)) is True
    assert _rodar(_recusa(_aliquota_sql(tenant, 2028, "0.08", "-0.001", "ato"), checagem)) is True
    assert _rodar(_recusa(_aliquota_sql(tenant, 2028, "0.08", "0.001", "   "), checagem)) is True
    assert _rodar(_recusa(_aliquota_sql(tenant, 2028, "0.08", "0.001", "ato"), checagem)) is False
    unica = asyncpg.UniqueViolationError
    assert _rodar(_recusa(_aliquota_sql(tenant, 2027, "0.08", "0.001", "ato"), unica)) is True

    # ISS nulo só em pendente; pendente com ISS continua válida (é o caso da falta de alíquota).
    sem_iss_fechada = (
        "insert into tax_assessments (id, tenant_id, competencia, status, total_iss, "
        f"total_tributos) values ('{uuid.uuid4()}', '{tenant}', '2026-10', 'closed', null, 1)"
    )
    assert _rodar(_recusa(sem_iss_fechada, checagem)) is True
    _rodar(
        _sql(
            "insert into tax_assessments (id, tenant_id, competencia, status, total_iss, "
            f"total_tributos) values ('{uuid.uuid4()}', '{tenant}', '2026-11', 'pending', null, null)",
            "select 1",
        )
    )

    recusada = _alembic("downgrade", "0039")
    assert recusada.returncode != 0, "downgrade com ISS indeterminado tem de recusar"
    assert "ISS indeterminado" in recusada.stderr
    assert _rodar(_sql(_ISS_ACEITA_NULO)) == "YES", "a recusa não pode deixar meia migration"

    _rodar(_sql(f"delete from tax_assessments where tenant_id = '{tenant}'", "select 1"))
    descida = _alembic("downgrade", "0039")
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_sql(_existe("tenant_aliquotas_ibscbs"))) == 0
    assert _rodar(_sql(_ISS_ACEITA_NULO)) == "NO"
    assert _rodar(_sql(_ISS_DEFAULT)) == "0"
    assert _rodar(_sql(_CHECK_ISS)) == 0
    # A 0039 continua lá: descer a 0040 não desfaz a anterior.
    assert _rodar(_sql(_CHECK_PENDENTE)) == 1

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert _rodar(_sql(_existe("tenant_aliquotas_ibscbs"))) == 1
    assert _rodar(_sql(_ISS_ACEITA_NULO)) == "YES"
    assert _rodar(_sql(_CHECK_ISS)) == 1


def _distribuicao_nfe_sql(tenant: uuid.UUID) -> str:
    return (
        "insert into dfe_distribuicao_controle (id, tenant_id, documento, cnpj, ambiente) values "
        f"('{uuid.uuid4()}', '{tenant}', 'nfe', '11222333000181', '2')"
    )


def _recebido_sql(tenant: uuid.UUID) -> str:
    return (
        "insert into documentos_recebidos (id, tenant_id, modelo, direcao, cnpj, ambiente, chave, nsu, "
        f"tipo, situacao, xml_resumo) values ('{uuid.uuid4()}', '{tenant}', 'nfe', 'recebido', "
        f"'11222333000181', '2', '{'5' * 44}', '000000000000001', 'resumo', 'autorizada', '<resNFe/>')"
    )


def test_migration_0041_e_reversivel_e_nao_desce_com_recebidos() -> None:
    """0041: `documentos_recebidos` e a NF-e nas tabelas de distribuição; com XML recebido, o downgrade recusa."""
    _preparar_banco()
    assert _alembic("upgrade", "head").returncode == 0
    assert _rodar(_sql(_existe("documentos_recebidos"))) == 1

    tenant = uuid.uuid4()
    _rodar(
        _sql(
            _TENANT.format(id=tenant),
            _distribuicao_nfe_sql(tenant),
            _recebido_sql(tenant),
            "select count(*) from documentos_recebidos",
        )
    )
    checagem = asyncpg.CheckViolationError
    # Uma linha por chave no escopo; o conteúdo do tipo é obrigatório; modelo fora da lista é recusado.
    assert _rodar(_recusa(_recebido_sql(tenant), asyncpg.UniqueViolationError)) is True
    sem_conteudo = _recebido_sql(uuid.uuid4()).replace("'<resNFe/>'", "null")
    assert _rodar(_recusa(sem_conteudo, checagem)) is True
    outro_modelo = _recebido_sql(tenant).replace("'nfe', 'recebido'", "'nfce', 'recebido'")
    assert _rodar(_recusa(outro_modelo, checagem)) is True

    recusada = _alembic("downgrade", "0040")
    assert recusada.returncode != 0, "downgrade com documento recebido gravado tem de recusar"
    assert "XML fiscal de terceiro" in recusada.stderr
    assert _rodar(_sql(_existe("documentos_recebidos"))) == 1, (
        "a recusa não pode deixar meia migration"
    )

    _rodar(_sql(f"delete from documentos_recebidos where tenant_id = '{tenant}'", "select 1"))
    ainda = _alembic("downgrade", "0040")
    assert ainda.returncode != 0
    assert "0 documento(s) recebido(s) e 1 linha(s) de distribuição da NF-e" in ainda.stderr

    _rodar(_sql(f"delete from dfe_distribuicao_controle where tenant_id = '{tenant}'", "select 1"))
    descida = _alembic("downgrade", "0040")
    assert descida.returncode == 0, descida.stderr
    assert _rodar(_sql(_existe("documentos_recebidos"))) == 0
    # De volta ao CHECK da 0036: só MDF-e na distribuição.
    assert _rodar(_recusa(_distribuicao_nfe_sql(tenant), checagem)) is True

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert _rodar(_sql(_existe("documentos_recebidos"))) == 1
    assert _rodar(_recusa(_distribuicao_nfe_sql(tenant), checagem)) is False
    _rodar(_sql(f"delete from tenants where id = '{tenant}'", "select 1"))


def _distribuicao_cte_sql(tenant: uuid.UUID) -> str:
    return (
        "insert into dfe_distribuicao_documentos (id, tenant_id, documento, cnpj, ambiente, nsu, schema, xml) "
        f"values ('{uuid.uuid4()}', '{tenant}', 'cte', '11222333000181', '2', '000000000000001', "
        "'procCTe_v4.00.xsd', '<cteProc/>')"
    )


def _controle_cte_sql(tenant: uuid.UUID) -> str:
    return _distribuicao_nfe_sql(tenant).replace("'nfe'", "'cte'")


def test_migration_0042_e_reversivel_e_nao_desce_com_distribuicao_de_cte() -> None:
    """0042: o CT-e nas duas tabelas de distribuição; com XML de CT-e distribuído, o downgrade recusa."""
    _preparar_banco()
    assert _alembic("upgrade", "head").returncode == 0
    checagem = asyncpg.CheckViolationError
    tenant = uuid.uuid4()
    _rodar(
        _sql(
            _TENANT.format(id=tenant),
            _controle_cte_sql(tenant),
            _distribuicao_cte_sql(tenant),
            "select count(*) from dfe_distribuicao_documentos",
        )
    )
    outro = _controle_cte_sql(uuid.uuid4()).replace("'cte'", "'cteos'")
    assert _rodar(_recusa(outro, checagem)) is True, "documento fora da lista continua recusado"

    recusada = _alembic("downgrade", "0041")
    assert recusada.returncode != 0, "downgrade com distribuição de CT-e gravada tem de recusar"
    assert "2 linha(s) de distribuição do CT-e" in recusada.stderr
    em_producao = _controle_cte_sql(tenant).replace("'2')", "'1')")
    assert _rodar(_recusa(em_producao, checagem)) is False, (
        "a recusa não pode deixar meia migration"
    )

    _rodar(_sql(f"delete from tenants where id = '{tenant}'", "select 1"))
    descida = _alembic("downgrade", "0041")
    assert descida.returncode == 0, descida.stderr
    sem_cte = uuid.uuid4()
    _rodar(_sql(_TENANT.format(id=sem_cte), "select 1"))
    # De volta ao CHECK da 0041: NF-e e MDF-e, sem CT-e, nas duas tabelas.
    assert _rodar(_recusa(_controle_cte_sql(sem_cte), checagem)) is True
    assert _rodar(_recusa(_distribuicao_cte_sql(sem_cte), checagem)) is True
    assert _rodar(_recusa(_distribuicao_nfe_sql(sem_cte), checagem)) is False

    subida = _alembic("upgrade", "head")
    assert subida.returncode == 0, subida.stderr
    assert _rodar(_recusa(_controle_cte_sql(sem_cte), checagem)) is False
    assert _rodar(_recusa(_distribuicao_cte_sql(sem_cte), checagem)) is False
    _rodar(_sql(f"delete from tenants where id = '{sem_cte}'", "select 1"))
