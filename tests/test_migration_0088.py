"""Migration 0088 (DF-e do `/v1` da NF-e por interessado e ambiente): subida, descida e subida com dados.

Banco dedicado (`notasbr_migracoes`), como o roundtrip geral. O que já existia fica sem identidade; o controle anotado
por par ganha a sua linha; a descida nunca apaga documento e é recusada quando o esquema anterior não o representa.
"""

from __future__ import annotations

import json
import subprocess
import sys
import uuid

import asyncpg

from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

TENANT = uuid.UUID("00000000-0000-0000-0000-000000008801")
UM, OUTRO = "11222333000181", "11444777000161"


async def _executar(sql: str, *argumentos: object) -> list[asyncpg.Record]:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return await conexao.fetch(sql, *argumentos)
    finally:
        await conexao.close()


def _sql(sql: str, *argumentos: object) -> list[tuple[object, ...]]:
    return [tuple(linha) for linha in _rodar(_executar(sql, *argumentos))]


def _n(numero: int) -> str:
    return f"{numero:015d}"


def _documentos() -> list[tuple[object, ...]]:
    return _sql(
        "select id, nsu, schema, chave, xml, created_at from dfe_documentos where tenant_id = $1 order by nsu, xml",
        TENANT,
    )


def _controles(colunas: str) -> list[tuple[object, ...]]:
    return _sql(
        f"select {colunas} from dfe_controle where tenant_id = $1 order by cnpj nulls first, ambiente",
        TENANT,
    )


def _novo_documento(cnpj: str, ambiente: str, nsu: int) -> None:
    _sql(
        "insert into dfe_documentos (id, tenant_id, cnpj, ambiente, nsu, schema, xml) "
        "values (gen_random_uuid(), $1, $2, $3, $4, 'resNFe', $5)",
        TENANT,
        cnpj,
        ambiente,
        _n(nsu),
        cnpj,
    )


def test_sobe_desce_e_sobe_com_documento_de_dois_cnpjs_sem_apagar_nenhum() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    _sql("delete from tenants where id = $1", TENANT)
    assert _alembic("downgrade", "0083").returncode == 0
    try:
        _sql(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            "values ($1, 'mig-0088', 'Migração 0088', 'mig-0088', 'mig-0088')",
            TENANT,
        )
        cursores = {
            f"2:{UM}": {"nsu": _n(7), "avulsos": [9]},
            f"1:{OUTRO}": {"nsu": _n(3)},
        }
        # Pares sem `nsu` (só a espera de um 656 em `consNSU`, ou só `avulsos`): não viram linha com cursor zero.
        sem_cursor = {
            f"1:{UM}": {"espera_ate": "2026-12-01T10:00:00+00:00"},
            f"2:{OUTRO}": {"avulsos": [4]},
        }
        pulados = [{"de": _n(1), "ate": _n(2), "ambiente": "2", "interessado": UM}]
        _sql(
            "insert into dfe_controle (id, tenant_id, ultimo_nsu, max_nsu, cursores, intervalos_pulados, "
            "barrado_desde, barrado_motivo) "
            "values (gen_random_uuid(), $1, $2, $3, $4::text::jsonb, $5::text::jsonb, "
            "'2026-12-01T10:00:00+00:00', 'consumo_indevido')",
            TENANT,
            _n(7),
            _n(8),
            json.dumps({**cursores, **sem_cursor}),
            json.dumps(pulados),
        )
        _sql(
            "insert into dfe_documentos (id, tenant_id, nsu, schema, xml) "
            "values (gen_random_uuid(), $1, $2, 'resNFe', '<a/>')",
            TENANT,
            _n(5),
        )
        antes = _documentos()

        subida = _alembic("upgrade", "head")
        assert subida.returncode == 0, subida.stderr
        assert _documentos() == antes
        assert _sql("select cnpj, ambiente from dfe_documentos where tenant_id = $1", TENANT) == [
            (None, None)
        ]
        linhas = _controles("cnpj, ambiente, ultimo_nsu, max_nsu, cursores, intervalos_pulados")
        # Cada par leva o máximo antigo (marcado como herdado, porque são vários) e o que barrava o controle.
        assert [linha[:4] for linha in linhas] == [
            (None, None, _n(7), _n(8)),
            (UM, "2", _n(7), _n(8)),
            (OUTRO, "1", _n(3), _n(8)),
        ]
        assert json.loads(str(linhas[1][4])) == {
            f"2:{UM}": {**cursores[f"2:{UM}"], "max_herdado": True}
        }
        assert [linha[0] for linha in _controles("barrado_motivo")] == ["consumo_indevido"] * 3
        assert [json.loads(str(linha[5])) for linha in linhas[1:]] == [pulados, []]

        # Dois CNPJs com o mesmo NSU: o esquema anterior não os representa, e a descida não mexe em nada.
        _novo_documento(UM, "2", 6)
        _novo_documento(OUTRO, "1", 6)
        com_dois = _documentos()
        recusada = _alembic("downgrade", "0083")
        assert recusada.returncode != 0
        assert "1 NSU(s) com documento de mais de um interessado" in recusada.stderr
        assert _documentos() == com_dois
        assert len(_controles("id")) == 3

        # Com NSUs distintos, dois CNPJs descem: nenhum documento sai, e os controles voltam a ser um.
        _sql(
            "update dfe_documentos set nsu = $2 where tenant_id = $1 and cnpj = $3",
            TENANT,
            _n(11),
            OUTRO,
        )
        antes_da_descida = _documentos()
        # Par que a rota criou sem cursor aceito (zero): não pode puxar o cursor do tenant para trás.
        _sql(
            "insert into dfe_controle (id, tenant_id, cnpj, ambiente, ultimo_nsu, max_nsu) "
            "values (gen_random_uuid(), $1, $2, '2', $3, $3)",
            TENANT,
            OUTRO,
            _n(0),
        )
        descida = _alembic("downgrade", "0083")
        assert descida.returncode == 0, descida.stderr
        assert _documentos() == antes_da_descida
        ((ultimo, maximo, juntos, intervalos),) = _sql(
            "select ultimo_nsu, max_nsu, cursores, intervalos_pulados from dfe_controle where tenant_id = $1",
            TENANT,
        )
        assert (ultimo, maximo) == (_n(3), _n(8))
        assert json.loads(str(juntos)) == {
            chave: {**valor, **({"max_herdado": True} if chave in cursores else {})}
            for chave, valor in {**cursores, **sem_cursor}.items()
        }
        assert json.loads(str(intervalos)) == pulados

        outra_vez = _alembic("upgrade", "head")
        assert outra_vez.returncode == 0, outra_vez.stderr
        assert _documentos() == antes_da_descida
        assert [linha[:2] for linha in _controles("cnpj, ambiente")] == [
            (None, None),
            (UM, "2"),
            (OUTRO, "1"),
        ]
    finally:
        _sql("delete from tenants where id = $1", TENANT)
        assert _alembic("upgrade", "head").returncode == 0


def test_com_um_so_par_o_maximo_e_o_bloqueio_antigos_passam_a_ele() -> None:
    assert _alembic("upgrade", "head").returncode == 0
    _sql("delete from tenants where id = $1", TENANT)
    assert _alembic("downgrade", "0083").returncode == 0
    try:
        _sql(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            "values ($1, 'mig-0088', 'Migração 0088', 'mig-0088', 'mig-0088')",
            TENANT,
        )
        _sql(
            "insert into dfe_controle (id, tenant_id, ultimo_nsu, max_nsu, cursores, barrado_desde, "
            "barrado_motivo) values (gen_random_uuid(), $1, $2, $3, $4::text::jsonb, now(), 'sem_documentos')",
            TENANT,
            _n(50),
            _n(700),
            json.dumps({f"2:{UM}": {"nsu": _n(50)}}),
        )
        subida = _alembic("upgrade", "head")
        assert subida.returncode == 0, subida.stderr
        _, par = _controles(
            "cnpj, ultimo_nsu, max_nsu, barrado_motivo, cursores, barrado_desde is not null"
        )
        assert par[:4] == (UM, _n(50), _n(700), "sem_documentos")
        assert json.loads(str(par[4])) == {f"2:{UM}": {"nsu": _n(50), "max_herdado": True}}
        assert par[5] is True
    finally:
        _sql("delete from tenants where id = $1", TENANT)
        assert _alembic("upgrade", "head").returncode == 0


def test_documentos_sem_nsu_convivem_e_a_descida_com_dois_e_recusada() -> None:
    assert _alembic("upgrade", "head").returncode == 0
    _sql("delete from tenants where id = $1", TENANT)
    try:
        _sql(
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            "values ($1, 'mig-0088', 'Migração 0088', 'mig-0088', 'mig-0088')",
            TENANT,
        )
        for xml in ("<um/>", "<dois/>"):
            _sql(
                "insert into dfe_documentos (id, tenant_id, cnpj, ambiente, nsu, schema, xml) "
                "values (gen_random_uuid(), $1, $2, '2', $3, 'resNFe', $4)",
                TENANT,
                UM,
                _n(0),
                xml,
            )
        antes = _documentos()
        recusada = _alembic("downgrade", "0083")
        assert recusada.returncode != 0
        assert "2 documento(s) sem NSU" in recusada.stderr
        assert _documentos() == antes

        # Com um só, o esquema anterior o representa.
        _sql("delete from dfe_documentos where tenant_id = $1 and xml = '<dois/>'", TENANT)
        descida = _alembic("downgrade", "0083")
        assert descida.returncode == 0, descida.stderr
        assert len(_documentos()) == 1
    finally:
        _sql("delete from tenants where id = $1", TENANT)
        assert _alembic("upgrade", "head").returncode == 0
