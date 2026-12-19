"""Transação própria da trilha: o que fica gravado mesmo que a requisição desfaça.

**Por que um pool só dela.** Quem grava à parte está no meio da própria transação e já segura uma conexão do pool das
requisições. Pedir a segunda ao mesmo pool esgota: com todas as conexões na mão de quem espera por outra, ninguém anda.
Aqui a espera tem um sentido só: requisição espera pela trilha, e a trilha nunca pede conexão às requisições. Cada
gravação segura a conexão por um `INSERT` e o `COMMIT`, então a fila deste pool sempre anda.

A única coisa que uma gravação daqui pode esperar de uma requisição é a cabeça da cadeia de auditoria (`encadear`). Essa
espera tem teto (`lock_timeout`), e a do pool e a de abrir conexão também: no pior caso a gravação falha em segundos, não trava.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import asyncpg  # type: ignore[import-untyped]
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.session import obter_sessionmaker_trilha

logger = logging.getLogger(__name__)


@asynccontextmanager
async def transacao_da_trilha() -> AsyncGenerator[AsyncSession, None]:
    """Sessão confirmada na saída. Se o banco não gravar, `TRILHA_INDISPONIVEL` (503, pode repetir)."""
    try:
        async with obter_sessionmaker_trilha()() as sessao:
            yield sessao
            await sessao.commit()
    except (SQLAlchemyError, asyncpg.PostgresError, OSError) as exc:
        logger.error("trilha_indisponivel", extra={"erro": type(exc).__name__})
        raise ErroDeCliente(CodigoErro.TRILHA_INDISPONIVEL) from exc


__all__ = ["transacao_da_trilha"]
