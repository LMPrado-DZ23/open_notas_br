"""Migration 0076 (ONB-023): o contador por tenant, série e modelo vira um por emitente e ambiente, sem repetir nem pular.

Banco dedicado, com linhas no formato antigo (antes da 0076): série de um emissor só, série dividida por duas filiais,
série usada nos dois ambientes, as duas coisas juntas, faixa inutilizada, produtor rural, documento já apagado.
"""

from __future__ import annotations

import subprocess
import sys
import uuid
from typing import Any

import asyncpg
import pytest

from notasbr.chave import montar_chave
from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar, _url_banco_dedicado

ANTERIOR = "0068"
MATRIZ = "11222333000181"
FILIAL = "11222333000262"
CPF_NA_CHAVE = "00052998224725"
TIPO = {55: "nfe", 65: "nfce", 57: "cte", 67: "cteos", 58: "mdfe"}


async def _consultar(sql: str, *args: Any) -> list[asyncpg.Record]:
    conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
    try:
        return await conexao.fetch(sql, *args)
    finally:
        await conexao.close()


def _sql(sql: str, *args: Any) -> list[asyncpg.Record]:
    return _rodar(_consultar(sql, *args))  # type: ignore[return-value]


@pytest.fixture
def tenant():
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    descida = _alembic("downgrade", ANTERIOR)
    assert descida.returncode == 0, descida.stderr
    _sql("truncate tenants cascade")
    identificador = uuid.uuid4()
    _sql(
        "insert into tenants (id, slug, nome, status, api_key_prefix, api_key_hash) "
        "values ($1, $2, 'T', 'ativo', 'nb_x', $3)",
        identificador,
        f"num-{identificador.hex[:8]}",
        uuid.uuid4().hex * 2,
    )
    yield identificador
    _sql("truncate tenants cascade")
    assert _alembic("upgrade", "head").returncode == 0


def _documento(
    tenant: uuid.UUID,
    numero: int,
    *,
    cnpj: str = MATRIZ,
    ambiente: str = "producao",
    serie: int = 1,
    modelo: int = 55,
    chave_so_no_xml: bool = False,
) -> None:
    chave = montar_chave(
        c_uf="52",
        aamm="2611",
        cnpj=cnpj,
        modelo=str(modelo),
        serie=serie,
        numero=numero,
        tp_emis="1",
        c_nf=f"{uuid.uuid4().int % 10**8:08d}",
    )
    prefixo = {55: "NFe", 65: "NFe", 58: "MDFe"}.get(modelo, "CTe")
    _sql(
        "insert into fiscal_documents (id, tenant_id, tipo_documento, ambiente, chave, numero, serie, xml_assinado) "
        "values ($1, $2, $3, $4, $5, $6, $7, $8)",
        uuid.uuid4(),
        tenant,
        TIPO[modelo],
        ambiente,
        None if chave_so_no_xml else chave,
        str(numero),
        str(serie),
        f'<x><inf Id="{prefixo}{chave}"/></x>',
    )


def _contador(tenant: uuid.UUID, proximo: int, *, serie: int = 1, modelo: int = 55) -> None:
    _sql(
        "insert into numeracao_nfe (id, tenant_id, serie, modelo, proximo_numero) values ($1, $2, $3, $4, $5)",
        uuid.uuid4(),
        tenant,
        serie,
        modelo,
        proximo,
    )


def _inutilizada(tenant: uuid.UUID, fim: int, *, cnpj: str, tp_amb: str | None, cstat: str) -> None:
    _sql(
        "insert into nfe_inutilizacoes (id, tenant_id, cuf, ano, cnpj, modelo, serie, numero_inicial, "
        "numero_final, justificativa, cstat, xml_pedido) "
        "values ($1, $2, '52', '26', $3, '55', '1', $4, $5, 'x', $6, $7)",
        uuid.uuid4(),
        tenant,
        cnpj,
        str(fim - 1),
        str(fim),
        cstat,
        f"<infInut><tpAmb>{tp_amb}</tpAmb></infInut>" if tp_amb else None,
    )


def _subir() -> None:
    subida = _alembic("upgrade", "0076")
    assert subida.returncode == 0, subida.stderr


def _sequencias(modelo: int = 55, serie: int = 1) -> dict[tuple[str, str], int]:
    return {
        (linha["cnpj_emitente"], linha["ambiente"]): linha["proximo_numero"]
        for linha in _sql(
            "select * from numeracao_identidade where modelo = $1 and serie = $2", modelo, serie
        )
    }


def test_onb_023_serie_de_duas_filiais_e_dois_ambientes_continua_do_maior_numero_de_cada_uma(
    tenant,
) -> None:
    for numero, cnpj, ambiente in (
        (1, MATRIZ, "homologacao"),
        (2, MATRIZ, "producao"),
        (3, FILIAL, "producao"),
        (4, MATRIZ, "producao"),
        (5, FILIAL, "homologacao"),
    ):
        _documento(tenant, numero, cnpj=cnpj, ambiente=ambiente)
    _contador(tenant, 6)
    _subir()

    assert _sequencias() == {
        (MATRIZ, "1"): 5,
        (MATRIZ, "2"): 2,
        (FILIAL, "1"): 4,
        (FILIAL, "2"): 6,
    }
    notas = [linha["nota"] for linha in _sql("select nota from numeracao_identidade")]
    assert all("contador antigo da série 6" in nota for nota in notas)
    assert all("dividida por 4 identidades" in nota for nota in notas)


@pytest.mark.parametrize("modelo", sorted(TIPO))
def test_onb_023_serie_de_um_emissor_so_segue_a_sequencia_dele(tenant, modelo) -> None:
    """Todo modelo do contador antigo. O documento mais novo foi apagado: o contador lembra e vale."""
    _documento(tenant, 7, modelo=modelo, serie=3)
    _contador(tenant, 12, modelo=modelo, serie=3)
    # Número escolhido pelo cliente na v1 de transporte, adiante do contador: também foi usado.
    _documento(tenant, 40, modelo=modelo, serie=4)
    _contador(tenant, 2, modelo=modelo, serie=4)
    _subir()

    assert _sequencias(modelo, 3) == {(MATRIZ, "1"): 12}
    assert _sequencias(modelo, 4) == {(MATRIZ, "1"): 41}
    (linha,) = _sql("select nota from numeracao_identidade where serie = 3")
    assert "maior número usado 7; contador antigo da série 12" in linha["nota"]


def test_onb_023_faixa_inutilizada_e_chave_que_so_esta_no_xml_contam_como_numero_usado(
    tenant,
) -> None:
    _documento(tenant, 3)
    _documento(tenant, 9, cnpj=FILIAL, chave_so_no_xml=True)
    _inutilizada(tenant, 20, cnpj=MATRIZ, tp_amb="1", cstat="102")
    _inutilizada(tenant, 30, cnpj=MATRIZ, tp_amb="2", cstat="256")
    _inutilizada(tenant, 90, cnpj=MATRIZ, tp_amb="1", cstat="241")  # recusada: não vale
    _inutilizada(tenant, 50, cnpj="11444777000161", tp_amb=None, cstat="102")
    _subir()
    assert _sequencias() == {
        (MATRIZ, "1"): 21,
        (MATRIZ, "2"): 31,
        (FILIAL, "1"): 10,
        ("11444777000161", "1"): 51,
        ("11444777000161", "2"): 51,
    }


def test_onb_023_produtor_rural_entra_com_o_cpf_como_na_chave(tenant) -> None:
    _documento(tenant, 5, cnpj=CPF_NA_CHAVE, serie=920)
    _contador(tenant, 6, serie=920)
    _subir()
    assert _sequencias(serie=920) == {(CPF_NA_CHAVE, "1"): 6}


def test_onb_023_contador_sem_documento_vale_para_cada_cnpj_do_tenant(tenant) -> None:
    for municipio, cnpj in (("5208707", MATRIZ), ("3550308", FILIAL), ("3304557", None)):
        _sql(
            "insert into tenant_fiscal_configs (id, tenant_id, municipio_ibge, cnpj_prestador, regime_tributario, serie_dps) "
            "values ($1, $2, $3, $4, 1, '1')",
            uuid.uuid4(),
            tenant,
            municipio,
            cnpj,
        )
    _contador(tenant, 15)
    _contador(tenant, 1, serie=2)
    _subir()
    assert _sequencias() == {(c, a): 15 for c in (MATRIZ, FILIAL) for a in ("1", "2")}
    assert _sequencias(serie=2) == {}
    notas = {linha["nota"] for linha in _sql("select nota from numeracao_identidade")}
    assert notas == {
        "0076: contador antigo 15 sem documento que diga o emitente: vale para cada CNPJ do tenant"
    }


def test_0076_volta_com_o_maior_numero_e_sobe_de_novo(tenant) -> None:
    _documento(tenant, 1, ambiente="homologacao")
    _documento(tenant, 2)
    _contador(tenant, 3)
    _sql(
        "insert into numeracao_identidade (id, tenant_id, cnpj_emitente, modelo, serie, ambiente, proximo_numero) "
        "values ($1, $2, $3, 62, 1, '1', 8)",
        uuid.uuid4(),
        tenant,
        MATRIZ,
    )
    _subir()
    _sql("update numeracao_identidade set proximo_numero = 70 where modelo = 55 and ambiente = '1'")
    _sql(
        "insert into numeracao_identidade (id, tenant_id, cnpj_emitente, modelo, serie, ambiente, proximo_numero) "
        "values ($1, $2, $3, 58, 5, '1', 4)",
        uuid.uuid4(),
        tenant,
        MATRIZ,
    )

    descida = _alembic("downgrade", ANTERIOR)
    assert descida.returncode == 0, descida.stderr
    antigo = {
        (linha["modelo"], linha["serie"]): linha["proximo_numero"]
        for linha in _sql("select * from numeracao_nfe")
    }
    assert antigo == {(55, 1): 70, (58, 5): 4}
    assert _sequencias(62) == {(MATRIZ, "1"): 8}, "a numeração da NFCom não é desta migration"
    assert _sequencias() == {}
    with pytest.raises(asyncpg.CheckViolationError):
        _sql(
            "insert into numeracao_identidade (id, tenant_id, cnpj_emitente, modelo, serie, ambiente) "
            "values ($1, $2, $3, 55, 1, '1')",
            uuid.uuid4(),
            tenant,
            MATRIZ,
        )
    _subir()
    # Com a série de novo dividida por dois ambientes, cada um volta ao que usou.
    assert _sequencias() == {(MATRIZ, "1"): 3, (MATRIZ, "2"): 2}
