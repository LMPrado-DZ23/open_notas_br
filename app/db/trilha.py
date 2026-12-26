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

from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as EsperaDoPool
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.session import obter_sessionmaker_trilha

logger = logging.getLogger(__name__)

#: SQLSTATE em que o banco deixa de gravar por estado dele, não por erro nosso: conexão (08), credencial e banco
#: (28, 3D), somente leitura e transação ociosa derrubada (25006, 25P03), impasse e serialização (40), recurso (53),
#: trava não obtida (55P03), cancelamento ou desligamento (57), sistema (58), erro interno do servidor (XX), teto da
#: transação (25P04) e plano em cache invalidado por migração (0A000, `InvalidCachedStatementError`).
SQLSTATES_DE_INDISPONIBILIDADE = (
    "08",
    "0A000",
    "25006",
    "25P03",
    "25P04",
    "28",
    "3D",
    "40",
    "53",
    "55P03",
    "57",
    "58",
    "XX",
)


def _indisponivel(exc: Exception) -> bool:
    """Erro de programação (SQL errado, restrição violada, tipo inválido) não é indisponibilidade."""
    if isinstance(exc, OSError | EsperaDoPool):
        return True
    if isinstance(exc, DBAPIError):
        if exc.connection_invalidated:
            return True
        exc = exc.orig or exc
    return str(getattr(exc, "sqlstate", "")).startswith(SQLSTATES_DE_INDISPONIBILIDADE)


@asynccontextmanager
async def transacao_da_trilha() -> AsyncGenerator[AsyncSession, None]:
    """Sessão confirmada na saída. Se o banco não gravar, `TRILHA_INDISPONIVEL` (503, pode repetir); erro nosso sobe como é."""
    try:
        async with obter_sessionmaker_trilha()() as sessao:
            yield sessao
            await sessao.commit()
    except Exception as exc:
        if not _indisponivel(exc):
            raise
        logger.error("trilha_indisponivel", extra={"erro": type(exc).__name__})
        raise ErroDeCliente(CodigoErro.TRILHA_INDISPONIVEL) from exc


__all__ = ["transacao_da_trilha"]
