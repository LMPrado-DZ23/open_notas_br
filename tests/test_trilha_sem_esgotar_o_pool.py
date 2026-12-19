"""A trilha à parte não disputa conexão com as requisições: pool cheio de quem espera por ela não trava ninguém."""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from collections.abc import AsyncIterator

import pytest
from app.certificates import service as certificados
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings
from app.core.crypto import ErroDeCriptografia
from app.db import session as banco
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.certificado_uso import CertificadoUso
from app.nfe.transporte_tenant import certificado_para_conexao
from sqlalchemy import func, select, text

from tests.test_certificado_trilha_duravel import _auditar, _registro

POOL = 3
#: Com a segunda conexão no mesmo pool, cada requisição esperaria os 30 s do `pool_timeout`.
LIMITE_S = 12


@pytest.fixture
async def pool_pequeno(sessao_db) -> AsyncIterator[None]:
    await sessao_db.close()
    await banco.dispose_engine()
    banco._engine = banco.criar_engine(Settings(db_pool_size=POOL, db_max_overflow=0))
    yield
    await banco.dispose_engine()


async def _contar(modelo) -> int:
    async with banco.obter_sessionmaker()() as outra:
        return int(await outra.scalar(select(func.count()).select_from(modelo)) or 0)


async def _abrir_as_conexoes() -> None:
    """Os dois pools já conectados: o teste mede a fila, não o tempo de abrir conexão numa máquina carregada."""
    for fabrica, quantas in (
        (banco.obter_sessionmaker(), POOL),
        (banco.obter_sessionmaker_trilha(), Settings().db_trilha_pool_size),
    ):
        juntas = asyncio.Barrier(quantas)

        async def abrir(fabrica=fabrica, juntas=juntas) -> None:
            async with fabrica() as sessao:
                await sessao.execute(text("SELECT 1"))
                await juntas.wait()

        await asyncio.gather(*(abrir() for _ in range(quantas)))


@pytest.mark.parametrize("caso", ["transmissao", "falha", "auditoria"])
async def test_pool_cheio_de_requisicoes_que_gravam_a_parte(sessao_db, pool_pequeno, caso) -> None:
    async with banco.obter_sessionmaker()() as preparo:
        envelope = b"envelope-invalido" if caso == "falha" else None
        registro = await _registro(preparo, pfx_selado=envelope)
    await _abrir_as_conexoes()
    juntas = asyncio.Barrier(POOL)

    async def requisicao() -> None:
        async with banco.obter_sessionmaker()() as sessao:
            await sessao.execute(text("SELECT 1"))  # a transação da requisição já tem a conexão
            await juntas.wait()
            if caso == "transmissao":
                await certificado_para_conexao(sessao, registro.tenant_id)
            elif caso == "falha":
                with pytest.raises(ErroDeCriptografia):
                    await certificados.abrir_para_uso(sessao, registro, operacao="assinatura")
            else:
                await auditoria.registrar_a_parte(
                    sessao,
                    acao="teste.fato",
                    recurso_tipo="teste",
                    ator="teste",
                    tenant_id=registro.tenant_id,
                )
            await sessao.rollback()

    inicio = time.monotonic()
    async with asyncio.timeout(LIMITE_S):
        await asyncio.gather(*(requisicao() for _ in range(POOL * 4)))
    assert time.monotonic() - inicio < LIMITE_S
    assert await _contar(AuditoriaEvento if caso == "auditoria" else CertificadoUso) == POOL * 4


async def test_quem_segura_a_cadeia_nao_trava_com_a_fila_da_trilha(sessao_db, monkeypatch) -> None:
    """O único ciclo possível: o pool da trilha cheio de quem espera a cadeia que esta requisição segura."""
    monkeypatch.setattr(banco, "ESPERA_DA_TRILHA_MS", 1_000)
    registro = await _registro(sessao_db)
    await _auditar(sessao_db, registro.tenant_id)
    fila = Settings().db_trilha_pool_size + 2

    async def outra() -> None:
        async with banco.obter_sessionmaker()() as sessao:
            with pytest.raises(ErroDeCliente) as erro:
                await auditoria.registrar_a_parte(
                    sessao,
                    acao="teste.fato",
                    recurso_tipo="teste",
                    ator="teste",
                    tenant_id=registro.tenant_id,
                )
            assert erro.value.codigo is CodigoErro.TRILHA_INDISPONIVEL

    tarefas = [asyncio.create_task(outra()) for _ in range(fila)]
    await asyncio.sleep(0.5)
    async with asyncio.timeout(LIMITE_S):
        # A espera pela cadeia tem teto: a fila devolve as conexões, e esta requisição grava.
        await certificado_para_conexao(sessao_db, registro.tenant_id)
        assert await _contar(CertificadoUso) == 1
        await asyncio.gather(*tarefas)
    await sessao_db.rollback()


@pytest.fixture
def conferencia_boa(monkeypatch) -> None:
    """A conferência da revogação não tem o que auditar: só o uso vai à trilha."""

    async def nada(*_: object, **__: object) -> None:
        return None

    monkeypatch.setattr(certificados, "_registrar_conferencia", nada)


@pytest.fixture
async def trilha_fora(sessao_db) -> AsyncIterator[None]:
    """Só o banco da trilha fora do ar."""
    motor = banco.criar_engine(
        Settings(database_url="postgresql+asyncpg://x:x@127.0.0.1:1/nada", db_pool_size=1)
    )
    banco._trilha_engine = motor
    banco._trilha_sessionmaker = banco.async_sessionmaker(bind=motor)
    yield
    await banco.dispose_engine()


@pytest.mark.parametrize("boa", [True, False], ids=["uso", "revogacao"])
async def test_sem_trilha_o_certificado_nao_sai_para_a_transmissao(
    sessao_db, trilha_fora, caplog, request, boa: bool
) -> None:
    if boa:
        request.getfixturevalue("conferencia_boa")
    registro = await _registro(sessao_db)
    with caplog.at_level(logging.ERROR), pytest.raises(ErroDeCliente) as erro:
        await certificado_para_conexao(sessao_db, registro.tenant_id)
    assert erro.value.codigo is CodigoErro.TRILHA_INDISPONIVEL
    assert "trilha_indisponivel" in [r.message for r in caplog.records]


async def test_sem_trilha_a_falha_de_abertura_continua_sendo_o_erro(
    sessao_db, trilha_fora, caplog
) -> None:
    registro = await _registro(sessao_db, pfx_selado=b"envelope-invalido")
    with caplog.at_level(logging.ERROR), pytest.raises(ErroDeCriptografia):
        await certificados.abrir_para_uso(sessao_db, registro, operacao="assinatura")
    (log,) = [r for r in caplog.records if r.message == "certificado_uso_nao_registrado"]
    assert (log.operacao, log.erro_tipo) == ("assinatura", "ErroDeCriptografia")
    assert log.certificado_id == str(registro.id)


async def test_banco_que_nao_responde_a_conexao_tem_teto(
    sessao_db, conferencia_boa, monkeypatch
) -> None:
    """O servidor aceita o TCP e cala: sem teto próprio, o `asyncpg` esperaria 60 s."""
    registro = await _registro(sessao_db)
    calado = socket.create_server(("127.0.0.1", 0))
    porta = calado.getsockname()[1]
    conf = Settings(database_url=f"postgresql+asyncpg://x:x@127.0.0.1:{porta}/nada")
    monkeypatch.setattr(banco, "ESPERA_DA_TRILHA_MS", 500)
    monkeypatch.setattr(banco, "get_settings", lambda: conf)
    banco._trilha_engine = banco._trilha_sessionmaker = None
    with calado, pytest.raises(ErroDeCliente) as erro:
        async with asyncio.timeout(LIMITE_S):
            await certificado_para_conexao(sessao_db, registro.tenant_id)
    assert erro.value.codigo is CodigoErro.TRILHA_INDISPONIVEL


async def test_assinatura_nao_depende_da_trilha_fora_da_conferencia(
    sessao_db, trilha_fora, conferencia_boa
) -> None:
    """O uso com sucesso na assinatura vai na transação da operação, sem segunda conexão."""
    registro = await _registro(sessao_db)
    await certificados.abrir_para_uso(sessao_db, registro, operacao="assinatura")
    await sessao_db.commit()
    assert await _contar(CertificadoUso) == 1


async def test_pool_da_trilha_tem_o_tamanho_configurado_e_nao_passa_dele(
    sessao_db, monkeypatch
) -> None:
    monkeypatch.setattr(banco, "get_settings", lambda: Settings(db_trilha_pool_size=2))
    await banco.dispose_engine()
    banco.obter_sessionmaker_trilha()
    pool = banco._trilha_engine.pool
    assert (pool.size(), pool._max_overflow, pool._timeout) == (2, 0, 5.0)
    async with banco.obter_sessionmaker_trilha()() as sessao:
        assert await sessao.scalar(text("SHOW lock_timeout")) == "5s"
        assert await sessao.scalar(text("SHOW statement_timeout")) == "10s"
    await banco.dispose_engine()
    assert banco._trilha_engine is None and banco._trilha_sessionmaker is None
