"""Disputa por uma linha do banco (o documento fiscal, por padrão), sem relógio: outra sessão grava durante a chamada de rede.

`GravacaoConcorrente` abre a segunda sessão, altera a linha e a segura **sem commit**. O commit sai no
instante em que a sessão sob teste manda ao PostgreSQL o primeiro comando que disputa a linha (`SELECT ... FOR
UPDATE` ou `UPDATE`). A ordem vem desse comando, não de espera:

- quem relê com trava espera o commit e enxerga a gravação concorrente;
- quem decide pela leitura antiga (sem reler, relendo sem trava ou sem `populate_existing`) sobrescreve, e o
  teste falha.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from app.core import retorno_de_evento
from app.db.base import Base
from app.db.models.invoice import FiscalDocument
from app.db.session import obter_engine, obter_sessionmaker
from sqlalchemy import delete, event, update


class GravacaoConcorrente:
    """Uso: `async with GravacaoConcorrente() as outra:` e, dentro do transporte, `await outra.segurar(...)`."""

    def __init__(self) -> None:
        self._disputada = asyncio.Event()
        self._solta: asyncio.Task[None] | None = None
        self._sessao = obter_sessionmaker()()
        self._tabela = ""

    async def __aenter__(self) -> GravacaoConcorrente:
        return self

    async def segurar(
        self, linha_id: uuid.UUID, modelo: type[Base] = FiscalDocument, **valores: object
    ) -> None:
        """Grava `valores` na linha e a segura até alguém disputá-la."""
        await self._sessao.execute(update(modelo).where(modelo.id == linha_id).values(**valores))
        self._tabela = modelo.__tablename__
        event.listen(obter_engine().sync_engine, "before_cursor_execute", self._observar)
        self._solta = asyncio.create_task(self._soltar())

    async def _soltar(self) -> None:
        await self._disputada.wait()
        await self._sessao.commit()

    def _observar(self, _conexao, _cursor, comando: str, *_resto) -> None:
        if self._tabela in comando and (
            "FOR UPDATE" in comando or comando.startswith(f"UPDATE {self._tabela}")
        ):
            self._disputada.set()

    async def __aexit__(self, *_exc: object) -> None:
        # Se ninguém disputou a linha, o commit sai aqui e o teste vê a gravação concorrente intacta.
        self._disputada.set()
        if self._solta is not None:
            await self._solta
            event.remove(obter_engine().sync_engine, "before_cursor_execute", self._observar)
        await self._sessao.close()


async def gravar(
    linha_id: uuid.UUID, modelo: type[Base] = FiscalDocument, **valores: object
) -> None:
    """Grava e confirma por outra sessão, antes de devolver o controle."""
    async with obter_sessionmaker()() as outra:
        await outra.execute(update(modelo).where(modelo.id == linha_id).values(**valores))
        await outra.commit()


async def remover(documento_id: uuid.UUID) -> None:
    async with obter_sessionmaker()() as outra:
        await outra.execute(delete(FiscalDocument).where(FiscalDocument.id == documento_id))
        await outra.commit()


async def situacao_gravada(documento_id: uuid.UUID) -> tuple[str | None, str | None, str | None]:
    """`(codigo_status, protocolo, xml_autorizado)` lidos por uma sessão nova."""
    async with obter_sessionmaker()() as outra:
        documento = await outra.get(FiscalDocument, documento_id)
        assert documento is not None
        return documento.codigo_status, documento.protocolo, documento.xml_autorizado


def outro_envio_no_meio(
    monkeypatch, transporte_falso: dict, outro: Callable[[], Awaitable[Any]], respostas: list
) -> tuple[list[bytes], list[Any]]:
    """O primeiro envio passa do prazo da reserva na rede: o relógio anda e `outro()` corre inteiro antes da resposta dele.

    `respostas` na ordem dos envios (o primeiro responde `respostas[0]`, já depois de `outro`); exceção é queda. Devolve o
    que foi enviado e o que `outro` respondeu.
    """
    enviados: list[bytes] = []
    do_outro: list[Any] = []

    async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append(corpo)
        minha: bytes | Exception = respostas[len(enviados) - 1]
        if len(enviados) == 1:
            real = retorno_de_evento.agora
            passou = retorno_de_evento.RESERVA_DO_EVENTO + timedelta(seconds=1)
            monkeypatch.setattr(retorno_de_evento, "agora", lambda: real() + passou)
            do_outro.append(await outro())
        if isinstance(minha, Exception):
            raise minha
        return minha

    transporte_falso["impl"] = impl
    return enviados, do_outro


__all__ = [
    "GravacaoConcorrente",
    "gravar",
    "outro_envio_no_meio",
    "remover",
    "situacao_gravada",
]
