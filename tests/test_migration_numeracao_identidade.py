"""Migration 0076 (ONB-023): o contador por tenant, série e modelo vira um por emitente e ambiente, sem repetir nem pular.

Banco dedicado, com linhas no formato antigo (antes da 0076): série de um emissor só, série dividida por duas filiais,
série usada nos dois ambientes, as duas coisas juntas, faixa inutilizada, produtor rural, documento já apagado.
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
import uuid
from typing import Any

import asyncpg
import pytest
from app.nfe import numeracao
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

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


SEM_REGISTRO = "há número sem registro de quem o usou"


def _notas(serie: int = 1) -> dict[tuple[str, str], str]:
    linhas = _sql("select * from numeracao_identidade where serie = $1", serie)
    return {(x["cnpj_emitente"], x["ambiente"]): x["nota"] for x in linhas}


def _piso(serie: int = 1) -> int | None:
    linhas = _sql("select piso from numeracao_nfe where serie = $1", serie)
    return linhas[0]["piso"] if linhas else None


def _emissao_na_trilha(
    tenant: uuid.UUID, numero: int, *, cnpj: str, ambiente: str | None, acao: str = "nfe.emitir"
) -> None:
    chave = montar_chave(
        c_uf="52",
        aamm="2611",
        cnpj=cnpj,
        modelo="55",
        serie=1,
        numero=numero,
        tp_emis="1",
        c_nf="12345670",
    )
    detalhe = {"chave": chave} | ({} if ambiente is None else {"ambiente": ambiente})

    async def gravar() -> None:
        conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
        try:
            # A cadeia da trilha não é o que se testa: só a leitura das colunas.
            await conexao.execute("set session_replication_role = replica")
            await conexao.execute(
                "insert into auditoria_eventos (id, tenant_id, acao, recurso_tipo, recurso_id, ator, detalhe) "
                "values ($1, $2, $3, 'nfe', $4, 'x', $5)",
                uuid.uuid4(),
                tenant,
                acao,
                chave,
                json.dumps(detalhe),
            )
        finally:
            await conexao.close()

    _rodar(gravar())


def _filial_conhecida(tenant: uuid.UUID, cnpj: str = FILIAL, municipio: str = "5208707") -> None:
    _sql(
        "insert into tenant_fiscal_configs (id, tenant_id, municipio_ibge, cnpj_prestador, regime_tributario, serie_dps) "
        "values ($1, $2, $3, $4, 1, '1')",
        uuid.uuid4(),
        tenant,
        municipio,
        cnpj,
    )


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
    assert all(
        "contador antigo 6; série de 4 identidade(s); todo número tem registro" in n for n in notas
    )


@pytest.mark.parametrize("modelo", sorted(TIPO))
def test_onb_023_serie_de_um_emissor_so_segue_a_sequencia_dele(tenant, modelo) -> None:
    """Todo modelo do contador antigo. O documento mais novo foi apagado: o contador lembra e vale, nos dois ambientes."""
    _documento(tenant, 7, modelo=modelo, serie=3)
    _contador(tenant, 12, modelo=modelo, serie=3)
    # Número escolhido pelo cliente na v1 de transporte, adiante do contador: também foi usado.
    _documento(tenant, 40, modelo=modelo, serie=4)
    _contador(tenant, 2, modelo=modelo, serie=4)
    _subir()

    assert _sequencias(modelo, 3) == {(MATRIZ, "1"): 12, (MATRIZ, "2"): 12}
    assert _sequencias(modelo, 4) == {(MATRIZ, "1"): 41, (MATRIZ, "2"): 2}
    assert _notas(serie=3) == {
        (
            MATRIZ,
            "1",
        ): f"0076 salto de 8 a 11: {SEM_REGISTRO}; contador antigo 12; maior número desta identidade 7",
        (MATRIZ, "2"): f"0076 salto de 1 a 11: {SEM_REGISTRO}; contador antigo 12; "
        "maior número desta identidade nenhum",
    }
    assert "e o desta já passa do contador" in _notas(serie=4)[(MATRIZ, "1")]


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
    for numero in range(1, 6):
        _documento(tenant, numero, cnpj=CPF_NA_CHAVE, serie=920)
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
    assert set(_notas().values()) == {
        f"0076 salto de 1 a 14: {SEM_REGISTRO}; contador antigo 15; maior número desta identidade nenhum"
    }


def test_onb_023_producao_sem_historico_na_serie_usada_em_homologacao_fica_marcada(tenant) -> None:
    """Homologação usou de 1 a 200 (contador 201); a produção do mesmo CNPJ não emitiu aqui e pode ter usado de 1 a 150
    em outro sistema. Todo número tem registro, então não há salto: a produção parte do 1, e a linha dela é marcada para
    a consulta do docs/OPERACAO.md §4.1 a listar antes da primeira emissão."""
    for numero in range(1, 201):
        _documento(tenant, numero, ambiente="homologacao")
    _filial_conhecida(tenant)
    _contador(tenant, 201)
    _contador(tenant, 1, serie=2)
    _subir()

    assert _sequencias() == {(MATRIZ, "2"): 201, (MATRIZ, "1"): 1, (FILIAL, "1"): 1}
    notas = _notas()
    for cnpj in (MATRIZ, FILIAL):
        assert notas[(cnpj, "1")].startswith(
            "0076 produção sem histórico: a série tinha o contador antigo em 201"
        )
    assert "todo número tem registro" in notas[(MATRIZ, "2")]
    assert _sequencias(serie=2) == {}
    listadas = _sql(
        "SELECT cnpj_emitente FROM numeracao_identidade WHERE nota LIKE '0076 produção sem histórico%' "
        "ORDER BY cnpj_emitente"
    )
    assert [linha["cnpj_emitente"] for linha in listadas] == sorted((MATRIZ, FILIAL))


def test_onb_023_producao_com_historico_proprio_nao_e_marcada(tenant) -> None:
    for numero, ambiente in ((1, "homologacao"), (2, "producao"), (3, "homologacao")):
        _documento(tenant, numero, ambiente=ambiente)
    _contador(tenant, 4)
    _subir()
    assert _sequencias() == {(MATRIZ, "1"): 3, (MATRIZ, "2"): 4}
    assert not any("sem histórico" in nota for nota in _notas().values())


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
    # Os números novos (até o 69) não têm documento aqui: de quem foram já não se sabe, e ninguém os repete.
    assert _sequencias() == {(MATRIZ, "1"): 70, (MATRIZ, "2"): 70}
    assert _sequencias(58, 5) == {(MATRIZ, "1"): 4, (MATRIZ, "2"): 4}


# ------------------------------------------------------------------ contador à frente dos documentos


def test_onb_023_contador_fixado_so_com_homologacao_vale_para_a_producao(tenant) -> None:
    """Caso 1: numeração trazida de outro sistema (5000) e só documentos de homologação."""
    for numero in range(1, 11):
        _documento(tenant, numero, ambiente="homologacao")
    _contador(tenant, 5000)
    _subir()
    assert _sequencias() == {(MATRIZ, "1"): 5000, (MATRIZ, "2"): 5000}
    assert _notas()[(MATRIZ, "1")].startswith("0076 salto de 1 a 4999: ")
    assert _notas()[(MATRIZ, "2")].startswith("0076 salto de 11 a 4999: ")


@pytest.mark.parametrize("com_filial", [False, True], ids=["caso-2", "caso-3"])
def test_onb_023_contador_fixado_depois_de_emitir_nao_volta_ao_ultimo_documento(
    tenant, com_filial
) -> None:
    for numero in range(1, 101):
        _documento(tenant, numero, ambiente="homologacao" if numero % 10 == 0 else "producao")
    if com_filial:
        _filial_conhecida(tenant)
    _contador(tenant, 5000)
    _subir()
    cnpjs = (MATRIZ, FILIAL) if com_filial else (MATRIZ,)
    assert _sequencias() == {(c, a): 5000 for c in cnpjs for a in ("1", "2")}


def test_onb_023_emitir_em_homologacao_depois_de_fixar_nao_esconde_o_avanco(tenant) -> None:
    """O contador é o maior documento mais um, e mesmo assim a produção usou o 4999 em outro sistema."""
    for numero in (1, 2, 3, 5000, 5001):
        _documento(tenant, numero, ambiente="homologacao")
    _contador(tenant, 5002)
    _subir()
    assert _sequencias() == {(MATRIZ, "1"): 5002, (MATRIZ, "2"): 5002}


def test_onb_023_inutilizacao_de_um_cnpj_nao_explica_o_numero_dos_outros(tenant) -> None:
    for numero in (1, 2):
        _documento(tenant, numero)
    _filial_conhecida(tenant)
    _inutilizada(tenant, 3, cnpj=MATRIZ, tp_amb="1", cstat="102")
    _contador(tenant, 4)
    _subir()
    assert set(_sequencias().values()) == {4} and len(_sequencias()) == 4


def test_onb_023_a_trilha_diz_de_quem_foi_o_numero_do_documento_apagado(tenant) -> None:
    """Com a emissão na trilha, o avanço é só de quem emitiu; nota recebida e emissão de outro tenant não contam."""
    _documento(tenant, 1, ambiente="homologacao")
    _filial_conhecida(tenant)
    _emissao_na_trilha(tenant, 2, cnpj=MATRIZ, ambiente="producao", acao="v2.nfe.emitir")
    _emissao_na_trilha(tenant, 3, cnpj=FILIAL, ambiente="homologacao")
    _emissao_na_trilha(tenant, 800, cnpj="11444777000161", ambiente=None, acao="nfe.manifestacao")
    _contador(tenant, 4)
    _subir()
    # A filial só emitiu em homologação: a produção dela parte do 1, marcada para fixar o número (docs/OPERACAO.md §4.1).
    assert _sequencias() == {(MATRIZ, "2"): 2, (MATRIZ, "1"): 3, (FILIAL, "2"): 4, (FILIAL, "1"): 1}
    assert _notas()[(FILIAL, "1")].startswith("0076 produção sem histórico")
    assert _piso() is None


def test_onb_023_emissao_na_trilha_sem_ambiente_vale_para_os_dois(tenant) -> None:
    _documento(tenant, 1, ambiente="homologacao")
    _emissao_na_trilha(tenant, 2, cnpj=MATRIZ, ambiente=None)
    _contador(tenant, 3)
    _subir()
    assert _sequencias() == {(MATRIZ, "1"): 3, (MATRIZ, "2"): 3}


@pytest.mark.parametrize("contador", [4, None], ids=["contado", "sem-contador"])
def test_onb_023_documento_sem_chave_e_sem_xml_conta_como_numero_sem_dono(tenant, contador) -> None:
    for numero in (1, 2):
        _documento(tenant, numero)
    _documento(tenant, 3)
    _sql("update fiscal_documents set chave = null, xml_assinado = null where numero = '3'")
    if contador is not None:
        _contador(tenant, contador)
    _subir()
    assert _sequencias() == {(MATRIZ, "1"): 4, (MATRIZ, "2"): 4}
    assert _piso() == 4


@pytest.mark.parametrize("gravada", ["", "52-mal-formada"], ids=["vazia", "malformada"])
def test_onb_023_chave_que_nao_serve_na_coluna_vem_do_xml(tenant, gravada) -> None:
    for numero, cnpj in ((1, MATRIZ), (2, FILIAL)):
        _documento(tenant, numero, cnpj=cnpj)
    _sql("update fiscal_documents set chave = $1 where numero = '2'", gravada)
    _contador(tenant, 3)
    _subir()
    assert _sequencias() == {(MATRIZ, "1"): 2, (FILIAL, "1"): 3}


@pytest.mark.parametrize("gravado", ["12.ABC.345/01DE-35", "12abc34501de35"])
def test_onb_023_cnpj_mascarado_ou_minusculo_no_cadastro_e_o_mesmo_do_tenant(
    tenant, gravado
) -> None:
    """Nenhuma das colunas tem CHECK de forma; a do certificado (20) comporta a máscara, e as outras, a minúscula."""
    alfa = "12ABC34501DE35"
    _sql(
        "insert into tenant_certificates (id, tenant_id, apelido, cnpj, valido_de, valido_ate, fingerprint_sha256, "
        "pfx_selado, senha_selada) values ($1, $2, 'a', $3, now(), now(), $4, '', '')",
        uuid.uuid4(),
        tenant,
        gravado,
        uuid.uuid4().hex * 2,
    )
    if len(gravado) == 14:
        empresa = uuid.uuid4()
        _sql(
            "insert into empresas (id, tenant_id, cnpj_raiz, nome) values ($1, $2, '12ABC345', 'E')",
            empresa,
            tenant,
        )
        _sql(
            "insert into estabelecimentos (id, tenant_id, empresa_id, cnpj) values ($1, $2, $3, $4)",
            uuid.uuid4(),
            tenant,
            empresa,
            gravado,
        )
        _filial_conhecida(tenant, cnpj=gravado)
    _contador(tenant, 50)
    _subir()
    assert _sequencias() == {(alfa, "1"): 50, (alfa, "2"): 50}


def test_onb_023_serie_de_cpf_fixada_e_sem_documento_e_do_produtor_cadastrado(tenant) -> None:
    _filial_conhecida(tenant)
    _sql(
        "insert into produtores_rurais (id, tenant_id, serie, cpf, uf, ie) values ($1, $2, 920, $3, 'GO', '1')",
        uuid.uuid4(),
        tenant,
        CPF_NA_CHAVE[3:],
    )
    _contador(tenant, 300, serie=920)
    _contador(tenant, 40, serie=921)
    _subir()
    assert _sequencias(serie=920) == {(CPF_NA_CHAVE, "1"): 300, (CPF_NA_CHAVE, "2"): 300}
    # Ninguém cadastrado: nenhum CNPJ herda a série de CPF, e o piso espera o produtor.
    assert _sequencias(serie=921) == {} and _piso(921) == 40


def test_onb_023_quem_aparece_depois_parte_do_piso(tenant) -> None:
    _contador(tenant, 5000)
    _documento(tenant, 1, serie=2)
    _contador(tenant, 2, serie=2)
    _subir()
    assert _sequencias() == {(MATRIZ, a): 5000 for a in ("1", "2")}
    # O motor roda no esquema atual, que tem mais colunas do que o da 0076.
    assert _alembic("upgrade", "head").returncode == 0

    async def usar() -> list[int]:
        motor = create_async_engine(_url_banco_dedicado())
        try:
            async with AsyncSession(motor) as sessao, sessao.begin():
                da_filial = {"emitente": FILIAL, "ambiente": "1"}
                lido = await numeracao.proximo(sessao, tenant, **da_filial)
                primeiro = await numeracao.reservar(sessao, tenant, **da_filial)
                segundo = await numeracao.reservar(sessao, tenant, **da_filial)
                await numeracao.travar_contador(
                    sessao, tenant, emitente=FILIAL, ambiente="2", serie=1, modelo=55
                )
                travado = await numeracao.reservar(sessao, tenant, emitente=FILIAL, ambiente="2")
                sem_piso = await numeracao.reservar(sessao, tenant, **da_filial, serie=2)
                return [lido, primeiro, segundo, travado, sem_piso]
        finally:
            await motor.dispose()

    assert _rodar(usar()) == [5000, 5000, 5001, 5000, 1]
    assert _notas()[(FILIAL, "1")].endswith("partiu do piso da série")


def test_0076_recusa_a_reserva_da_versao_anterior(tenant) -> None:
    """Processo antigo ainda no ar: a reserva falha, dentro da transação da emissão, e nada é numerado duas vezes."""
    _documento(tenant, 1)
    _contador(tenant, 2)
    _subir()
    antiga = (
        "insert into numeracao_nfe (id, tenant_id, serie, modelo, proximo_numero) values ($1, $2, $3, 55, 2) "
        "on conflict (tenant_id, serie, modelo) do update set proximo_numero = numeracao_nfe.proximo_numero + 1"
    )
    for serie in (1, 9):
        with pytest.raises(asyncpg.PostgresError, match="pare-a"):
            _sql(antiga, uuid.uuid4(), tenant, serie)
    with pytest.raises(asyncpg.PostgresError, match="pare-a"):
        _sql("update numeracao_nfe set proximo_numero = proximo_numero - 1")
    assert _alembic("downgrade", ANTERIOR).returncode == 0
    _sql(antiga, uuid.uuid4(), tenant, 1)


class _Historico:
    """O sistema anterior com um tenant: contador único por série, e o que cada identidade usou de verdade."""

    def __init__(self, tenant: uuid.UUID, sorte: random.Random) -> None:
        self.tenant, self.sorte, self.contador = tenant, sorte, 1
        raiz = f"{sorte.randrange(10**8):08d}"
        self.cnpjs = [f"{raiz}{f:04d}{sorte.randrange(100):02d}" for f in (1, 2, 3)]
        self.usados: dict[tuple[str, str], set[int]] = {
            (c, a): set() for c in self.cnpjs for a in ("1", "2")
        }
        self.documentos: dict[int, tuple[str, str]] = {}
        self.trilha: dict[int, tuple[str, str]] = {}
        self.inutilizados: dict[int, tuple[str, str]] = {}
        for _ in range(sorte.randrange(1, 14)):
            sorte.choices(
                (
                    self.emitir,
                    self.fixar,
                    self.perder,
                    self.apagar,
                    self.inutilizar,
                    self.explicito,
                ),
                (10, 2, 1, 3, 1, 2),
            )[0]()

    def _quem(self) -> tuple[str, str]:
        return self.sorte.choice(list(self.usados))

    def _gravar(self, numero: int, quem: tuple[str, str]) -> None:
        self.usados[quem].add(numero)
        self.documentos[numero] = quem
        if self.sorte.random() < 0.5:
            self.trilha[numero] = quem

    def emitir(self) -> None:
        self._gravar(self.contador, self._quem())
        self.contador += 1

    def fixar(self) -> None:
        """Numeração de outro sistema: só o contador sabe que ela existiu."""
        ate = self.contador + self.sorte.randrange(5, 40)
        self.usados[self._quem()].update(range(1, ate))
        self.contador = ate

    def explicito(self) -> None:
        """`numero` no pedido do /v2: adiante do contador, que passa a ele mais um."""
        numero = self.contador + self.sorte.randrange(20)
        self._gravar(numero, self._quem())
        self.contador = numero + 1

    def perder(self) -> None:
        self.contador += 1

    def apagar(self) -> None:
        for numero in self.sorte.sample(sorted(self.documentos), len(self.documentos) // 2):
            del self.documentos[numero]

    def inutilizar(self) -> None:
        self.inutilizados[self.contador] = self._quem()
        self.usados[self.inutilizados[self.contador]].add(self.contador)
        self.contador += 1

    def linhas(self) -> dict[str, list[tuple[Any, ...]]]:
        def chave(numero: int, cnpj: str) -> str:
            return montar_chave(
                c_uf="52",
                aamm="2611",
                cnpj=cnpj,
                modelo="55",
                serie=1,
                numero=numero,
                tp_emis="1",
                c_nf="12345670",
            )

        nome = {"1": "producao", "2": "homologacao"}
        trilha = []
        for numero, (cnpj, amb) in self.trilha.items():
            detalhe = {"chave": chave(numero, cnpj)}
            if self.sorte.random() < 0.7:
                detalhe["ambiente"] = nome[amb]
            trilha.append(
                (
                    uuid.uuid4(),
                    self.tenant,
                    "nfe.emitir",
                    "nfe",
                    detalhe["chave"],
                    "x",
                    json.dumps(detalhe),
                )
            )
        return {
            "fiscal_documents (id, tenant_id, tipo_documento, ambiente, chave, numero, serie)": [
                (uuid.uuid4(), self.tenant, "nfe", nome[amb], chave(n, cnpj), str(n), "1")
                for n, (cnpj, amb) in self.documentos.items()
            ],
            "auditoria_eventos (id, tenant_id, acao, recurso_tipo, recurso_id, ator, detalhe)": trilha,
            "nfe_inutilizacoes (id, tenant_id, cuf, ano, cnpj, modelo, serie, numero_inicial, numero_final, "
            "justificativa, cstat, xml_pedido)": [
                (
                    uuid.uuid4(),
                    self.tenant,
                    "52",
                    "26",
                    cnpj,
                    "55",
                    "1",
                    str(n),
                    str(n),
                    "x",
                    "102",
                    f"<tpAmb>{amb}</tpAmb>",
                )
                for n, (cnpj, amb) in self.inutilizados.items()
            ],
            "numeracao_nfe (id, tenant_id, serie, modelo, proximo_numero)": [
                (uuid.uuid4(), self.tenant, 1, 55, self.contador)
            ],
        }


@pytest.mark.parametrize("semente", range(4))
def test_onb_023_propriedade_nenhum_numero_usado_volta_a_sair(tenant, semente) -> None:
    """200 históricos por semente, sem nenhum CNPJ cadastrado: quem não deixou documento só é alcançado pelo piso."""
    sorte = random.Random(semente)
    historicos = [_Historico(uuid.uuid4(), sorte) for _ in range(200)]

    async def semear_e_ler() -> None:
        conexao = await asyncpg.connect(_url_banco_dedicado().replace("+asyncpg", ""))
        try:
            await conexao.execute("set session_replication_role = replica")
            await conexao.executemany(
                "insert into tenants (id, slug, nome, status, api_key_prefix, api_key_hash) "
                "values ($1, $2, 'T', 'ativo', 'nb_x', $3)",
                [(h.tenant, h.tenant.hex, uuid.uuid4().hex * 2) for h in historicos],
            )
            for destino in historicos[0].linhas():
                valores = [v for h in historicos for v in h.linhas()[destino]]
                marcas = ", ".join(f"${i + 1}" for i in range(destino.count(",") + 1))
                if valores:
                    await conexao.executemany(f"insert into {destino} values ({marcas})", valores)
        finally:
            await conexao.close()

    _rodar(semear_e_ler())
    _subir()
    linhas = {
        (x["tenant_id"], x["cnpj_emitente"], x["ambiente"]): x["proximo_numero"]
        for x in _sql("select * from numeracao_identidade")
    }
    pisos = {x["tenant_id"]: x["piso"] for x in _sql("select * from numeracao_nfe")}
    saltos = somadas = 0
    for h in historicos:
        for (cnpj, ambiente), usados in h.usados.items():
            # O que `reservar` entrega primeiro: a linha, o piso da série ou o 1.
            sai = linhas.get((h.tenant, cnpj, ambiente)) or pisos[h.tenant] or 1
            assert sai > max(usados, default=0), (
                h.tenant,
                cnpj,
                ambiente,
                sai,
                sorted(usados)[-3:],
            )
        saltos += pisos[h.tenant] is not None
        somadas += pisos[h.tenant] is None and h.contador > 1
    assert saltos > 50 and somadas > 5, "o sorteio tem de passar pelos dois casos"

    assert _alembic("downgrade", ANTERIOR).returncode == 0
    antigos = {x["tenant_id"]: x["proximo_numero"] for x in _sql("select * from numeracao_nfe")}
    for h in historicos:
        # Nem o usado por alguém, nem o que o contador entregou e se perdeu sem documento.
        assert antigos[h.tenant] > max(max(u, default=0) for u in h.usados.values())
        assert antigos[h.tenant] >= h.contador
