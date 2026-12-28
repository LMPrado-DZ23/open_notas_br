"""Engine e sessão assíncronas do SQLAlchemy.

O engine é criado sob demanda e pode ser descartado, para que a suíte de testes
possa reapontar o `DATABASE_URL` entre execuções sem reiniciar o processo.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core import rastreamento
from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None
#: Engine do worker, com teto de consulta próprio (§62). Separado porque o worker roda em outro
#: processo e um lote dura minutos — herdar o teto da API abortaria o lote no meio.
_worker_engine: AsyncEngine | None = None
_worker_sessionmaker: async_sessionmaker[AsyncSession] | None = None
#: Engine da trilha à parte (`app/db/trilha.py`), com pool próprio: quem grava nela já segura uma conexão do outro.
_trilha_engine: AsyncEngine | None = None
_trilha_sessionmaker: async_sessionmaker[AsyncSession] | None = None
#: Tetos da trilha, em ms: cada gravação é um `INSERT`; a espera pela cabeça da cadeia, pelo pool e por conexão nova não passa
#: disto.
ESPERA_DA_TRILHA_MS = 5_000
#: Engine dos avisos de serviço (`app.webhooks.avisos`), com pool próprio: o aviso nasce dentro da chamada ao
#: autorizador, que pode estar segurando uma conexão do outro pool, e não pode disputar com ela.
_avisos_engine: AsyncEngine | None = None
_avisos_sessionmaker: async_sessionmaker[AsyncSession] | None = None
CONEXOES_DOS_AVISOS = 2
ESPERA_DOS_AVISOS_MS = 1_000


def criar_engine(
    settings: Settings | None = None, *, statement_timeout_ms: int | None = None
) -> AsyncEngine:
    """Cria um engine novo a partir da configuração.

    Os tempos vão como `server_settings` do asyncpg, então valem **no servidor**, para qualquer
    conexão do pool — não são timeout de cliente que só desiste de esperar enquanto o Postgres
    continua trabalhando e segurando a conexão.

    Sem `statement_timeout`, uma consulta patológica (apuração sobre tabela inteira, lock perdido)
    segura a conexão indefinidamente; com pool de 10, dez consultas travadas derrubam a API
    inteira. É proteção de disponibilidade, não de performance.
    """
    conf = settings or get_settings()
    # O worker pode receber teto próprio: um lote de emissões dura minutos, e o teto da API
    # (60 s) abortaria o meio do lote deixando estado parcial.
    teto = conf.db_statement_timeout_ms if statement_timeout_ms is None else statement_timeout_ms
    engine = create_async_engine(
        conf.database_url,
        echo=conf.db_echo,
        pool_size=conf.db_pool_size,
        max_overflow=conf.db_max_overflow,
        pool_pre_ping=True,
        # Erro do SQLAlchemy traz `[parameters: (...)]` no texto; o texto vai para log e coluna de erro.
        hide_parameters=True,
        pool_recycle=conf.db_pool_recycle_s,
        future=True,
        connect_args={
            "server_settings": {
                "statement_timeout": str(teto),
                "idle_in_transaction_session_timeout": str(conf.db_idle_tx_timeout_ms),
            }
        },
    )
    rastreamento.instrumentar_banco(engine)
    return engine


def obter_engine() -> AsyncEngine:
    """Engine do processo (criado na primeira chamada)."""
    global _engine
    if _engine is None:
        _engine = criar_engine()
        logger.debug("engine_criado")
    return _engine


def obter_sessionmaker() -> async_sessionmaker[AsyncSession]:
    """Fábrica de sessões ligada ao engine do processo."""
    global _sessionmaker
    if _sessionmaker is None:
        _sessionmaker = async_sessionmaker(
            bind=obter_engine(),
            expire_on_commit=False,
            autoflush=False,
        )
    return _sessionmaker


def obter_sessionmaker_worker() -> async_sessionmaker[AsyncSession]:
    """Fábrica do worker, com teto de consulta próprio.

    Por que não reusar a da API: desde §60 a API aplica `statement_timeout` de 60 s. Um lote de
    emissões dura minutos — herdar aquele teto abortaria o lote no meio, deixando documentos
    processados pela metade. O worker roda em processo próprio, então um engine separado aqui é
    isolamento, não duplicação acidental.
    """
    global _worker_engine, _worker_sessionmaker
    if _worker_sessionmaker is None:
        conf = get_settings()
        _worker_engine = criar_engine(
            conf, statement_timeout_ms=conf.db_statement_timeout_worker_ms
        )
        _worker_sessionmaker = async_sessionmaker(
            bind=_worker_engine,
            expire_on_commit=False,
            autoflush=False,
        )
        logger.debug("engine_worker_criado")
    return _worker_sessionmaker


def obter_sessionmaker_trilha() -> async_sessionmaker[AsyncSession]:
    """Fábrica da trilha à parte. Use por `app.db.trilha.transacao_da_trilha`, que confirma e traduz a falha."""
    global _trilha_engine, _trilha_sessionmaker
    if _trilha_sessionmaker is None:
        conf = get_settings()
        _trilha_engine = create_async_engine(
            conf.database_url,
            echo=conf.db_echo,
            pool_size=conf.db_trilha_pool_size,
            max_overflow=0,
            pool_timeout=ESPERA_DA_TRILHA_MS / 1000,
            pool_pre_ping=True,
            hide_parameters=True,
            pool_recycle=conf.db_pool_recycle_s,
            connect_args={
                # Abrir conexão nova também tem teto: o padrão do asyncpg é 60 s, e o do pool só conta a fila.
                "timeout": ESPERA_DA_TRILHA_MS / 1000,
                "server_settings": {
                    "statement_timeout": str(2 * ESPERA_DA_TRILHA_MS),
                    "lock_timeout": str(ESPERA_DA_TRILHA_MS),
                    "idle_in_transaction_session_timeout": str(conf.db_idle_tx_timeout_ms),
                },
            },
        )
        rastreamento.instrumentar_banco(_trilha_engine)
        _trilha_sessionmaker = async_sessionmaker(bind=_trilha_engine, expire_on_commit=False)
        logger.debug("engine_trilha_criado")
    return _trilha_sessionmaker


def obter_sessionmaker_avisos() -> async_sessionmaker[AsyncSession]:
    """Fábrica dos avisos de serviço: pool pequeno e tetos curtos (aviso perdido vira métrica, nunca espera)."""
    global _avisos_engine, _avisos_sessionmaker
    if _avisos_sessionmaker is None:
        conf = get_settings()
        _avisos_engine = create_async_engine(
            conf.database_url,
            echo=conf.db_echo,
            pool_size=CONEXOES_DOS_AVISOS,
            max_overflow=0,
            pool_timeout=ESPERA_DOS_AVISOS_MS / 1000,
            pool_pre_ping=True,
            hide_parameters=True,
            pool_recycle=conf.db_pool_recycle_s,
            connect_args={
                "timeout": ESPERA_DOS_AVISOS_MS / 1000,
                "server_settings": {
                    "statement_timeout": str(2 * ESPERA_DOS_AVISOS_MS),
                    "lock_timeout": str(ESPERA_DOS_AVISOS_MS),
                    "idle_in_transaction_session_timeout": str(conf.db_idle_tx_timeout_ms),
                },
            },
        )
        rastreamento.instrumentar_banco(_avisos_engine)
        _avisos_sessionmaker = async_sessionmaker(bind=_avisos_engine, expire_on_commit=False)
    return _avisos_sessionmaker


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Dependência do FastAPI: uma sessão por requisição.

    Faz `rollback` automático em exceção e sempre fecha a sessão, mesmo que o
    handler levante erro antes do commit.
    """
    fabrica = obter_sessionmaker()
    sessao = fabrica()
    try:
        yield sessao
    except Exception:
        await sessao.rollback()
        raise
    finally:
        await sessao.close()


async def dispose_engine() -> None:
    """Fecha o pool. Chamado no shutdown da aplicação."""
    global _engine, _sessionmaker, _worker_engine, _worker_sessionmaker
    global _trilha_engine, _trilha_sessionmaker, _avisos_engine, _avisos_sessionmaker
    if _engine is not None:
        await _engine.dispose()
        logger.debug("engine_descartado")
    if _worker_engine is not None:
        await _worker_engine.dispose()
        logger.debug("engine_worker_descartado")
    if _trilha_engine is not None:
        await _trilha_engine.dispose()
        logger.debug("engine_trilha_descartado")
    if _avisos_engine is not None:
        await _avisos_engine.dispose()
        logger.debug("engine_avisos_descartado")
    _engine = None
    _sessionmaker = None
    _worker_engine = None
    _worker_sessionmaker = None
    _trilha_engine = None
    _trilha_sessionmaker = None
    _avisos_engine = None
    _avisos_sessionmaker = None


def reset_engine() -> None:
    """Esquece o engine sem fechar (uso em teste que troca de banco)."""
    global _engine, _sessionmaker, _worker_engine, _worker_sessionmaker
    global _trilha_engine, _trilha_sessionmaker, _avisos_engine, _avisos_sessionmaker
    _engine = None
    _sessionmaker = None
    _worker_engine = None
    _worker_sessionmaker = None
    _trilha_engine = None
    _trilha_sessionmaker = None
    _avisos_engine = None
    _avisos_sessionmaker = None


async def ping() -> bool:
    """True se o banco responde a um `SELECT 1`."""
    from sqlalchemy import text

    try:
        async with obter_engine().connect() as conexao:
            resultado = await conexao.execute(text("SELECT 1"))
            return resultado.scalar_one() == 1
    except Exception as exc:
        logger.warning("banco_indisponivel", extra={"erro": str(exc)})
        return False
