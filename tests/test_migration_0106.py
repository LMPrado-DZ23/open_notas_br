"""Migration 0106 (fim da nota em EPEC nunca registrada, prazo da FS-DA e reserva da faixa a inutilizar): sobe, desce e sobe
com linhas gravadas."""

from __future__ import annotations

import subprocess
import sys
import uuid

import pytest

from tests.test_migration_0088 import _sql
from tests.test_migration_roundtrip import RAIZ, _alembic

TENANT = uuid.UUID("00000000-0000-0000-0000-000000010601")


def _apagar_o_tenant() -> None:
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
    descida = _alembic("downgrade", "0100")
    assert descida.returncode == 0, descida.stderr
    try:
        yield
    finally:
        _apagar_o_tenant()
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr


def _tem_a_coluna() -> bool:
    return bool(
        _sql(
            "select 1 from information_schema.columns where table_name = 'documentos_contingencia' "
            "and column_name = 'epec_ausente_desde'"
        )
    )


def _prazos() -> dict[str, float | None]:
    """Horas entre a emissão e o prazo, por `tpEmis`."""
    return {
        linha[0]: None if linha[1] is None else float(linha[1])
        for linha in _sql(
            "select tp_emis, extract(epoch from prazo_transmissao - emitido_em) / 3600 "
            "from documentos_contingencia where tenant_id = $1",
            TENANT,
        )
    }


def _criar_o_tenant() -> None:
    _sql(
        "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
        "values ($1, 'mig-0106', 'Migração 0106', 'mig-0106', 'mig-0106')",
        TENANT,
    )


def test_a_fsda_antiga_ganha_o_prazo_e_as_outras_ficam_como_estao() -> None:
    assert not _tem_a_coluna()
    _criar_o_tenant()
    # FS-DA e SVC sem prazo; o EPEC com um prazo próprio, que ninguém mexe.
    for tp_emis, horas in (("5", None), ("7", None), ("4", 10)):
        documento = uuid.uuid4()
        chave = f"{tp_emis}".rjust(44, "0")
        _sql(
            "insert into fiscal_documents (id, tenant_id, tipo_documento, ambiente, chave) "
            "values ($1, $2, 'NFE', 'HOMOLOGACAO', $3)",
            documento,
            TENANT,
            chave,
        )
        _sql(
            "insert into documentos_contingencia (id, tenant_id, fiscal_document_id, modelo, chave, tp_emis, uf, ambiente, "
            "autorizador, emitido_em, prazo_transmissao) values (gen_random_uuid(), $1, $2, '55', $3, $4, 'GO', '2', "
            "'normal', '2026-12-01T10:00:00-03:00', "
            "timestamptz '2026-12-01T10:00:00-03:00' + $5::int * interval '1 hour')",
            TENANT,
            documento,
            chave,
            tp_emis,
            horas,
        )
    antes = {"5": None, "7": None, "4": 10}
    assert _prazos() == antes
    subida = _alembic("upgrade", "0106")
    assert subida.returncode == 0, subida.stderr
    assert _tem_a_coluna() and _prazos() == {"5": 168, "7": None, "4": 10}
    descida = _alembic("downgrade", "0100")
    assert descida.returncode == 0, descida.stderr
    assert not _tem_a_coluna() and _prazos() == antes
    assert _alembic("upgrade", "head").returncode == 0
    conferencia = _alembic("check")
    assert conferencia.returncode == 0, conferencia.stdout + conferencia.stderr
    assert _prazos() == {"5": 168, "7": None, "4": 10}


def _inutilizar(
    numero: int, tp_amb: str | None, cstat: str | None = "102", retorno: str | None = None
) -> None:
    pedido = None if tp_amb is None else f"<infInut><tpAmb>{tp_amb}</tpAmb></infInut>"
    _sql(
        "insert into nfe_inutilizacoes (id, tenant_id, cuf, ano, cnpj, modelo, serie, numero_inicial, numero_final, "
        "justificativa, xml_pedido, cstat, proc_inutilizacao) values (gen_random_uuid(), $1, '52', '26', '11222333000181', '55', '1', "
        "$2::text, $2::text, 'faixa do teste da migration', $3, $4, $5)",
        TENANT,
        str(numero),
        pedido,
        cstat,
        retorno,
    )


def _ambientes() -> list[tuple[str, str | None]]:
    linhas = _sql(
        "select numero_inicial, ambiente from nfe_inutilizacoes where tenant_id = $1 order by numero_inicial, ambiente",
        TENANT,
    )
    return [(linha[0], linha[1]) for linha in linhas]


def test_a_faixa_ganha_o_ambiente_do_pedido_e_o_downgrade_nao_perde_reserva() -> None:
    _criar_o_tenant()
    _inutilizar(1, "1")
    _inutilizar(2, "2")
    _inutilizar(3, None)
    assert _alembic("upgrade", "0106").returncode == 0
    assert _ambientes() == [("1", "1"), ("2", "2"), ("3", None)]

    # A mesma faixa nos dois ambientes passa a caber; a versão anterior não a separa.
    _inutilizar(1, "2")
    recusada = _alembic("downgrade", "0100")
    assert (
        recusada.returncode != 0
        and "1 faixa(s) inutilizada(s) em mais de um ambiente" in recusada.stderr
    )
    _sql("delete from nfe_inutilizacoes where tenant_id = $1 and ambiente = '2'", TENANT)

    _inutilizar(4, "2", cstat=None)
    recusada = _alembic("downgrade", "0100")
    assert recusada.returncode != 0 and "1 faixa(s) em inutilização sem desfecho" in recusada.stderr
    _sql("update nfe_inutilizacoes set cstat = '102' where tenant_id = $1", TENANT)
    descida = _alembic("downgrade", "0100")
    assert descida.returncode == 0, descida.stderr


def test_a_faixa_da_simulacao_e_reconhecida_e_separada_da_real() -> None:
    _criar_o_tenant()
    _inutilizar(1, "2", retorno="<infInut><verAplic>SIMULADOR-ONB</verAplic></infInut>")
    _inutilizar(2, "2", retorno="<infInut><verAplic>SVRS</verAplic></infInut>")
    _inutilizar(3, "2")
    assert _alembic("upgrade", "0106").returncode == 0
    marcadas = "select numero_inicial from nfe_inutilizacoes where tenant_id = $1 and simulada"
    assert [linha[0] for linha in _sql(marcadas, TENANT)] == ["1"]
    # A mesma faixa, simulada e real, passa a caber; a versão anterior não as separa.
    _inutilizar(1, "2")
    recusada = _alembic("downgrade", "0100")
    assert recusada.returncode != 0 and "em mais de um ambiente" in recusada.stderr
    _sql("delete from nfe_inutilizacoes where tenant_id = $1 and simulada", TENANT)
    assert _alembic("downgrade", "0100").returncode == 0
