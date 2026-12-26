"""Geração de PDF fora do laço de eventos, num processo filho com prazo.

Desenhar um PDF é trabalho de CPU em Python puro, proporcional ao XML: dentro da rota assíncrona, a API inteira espera.

**Por que processo e não thread** (medido em 26/12/2026, NF-e de 2.500 itens, 1,7 MB, pior espera de outra requisição num
protótipo): 3,1 s no laço, 84 ms com thread, porque o desenho disputa o GIL, e 5 ms com processo. E thread não pode ser
interrompida: só o processo tem prazo de verdade. Na aplicação completa, o `/health/live` foi de 3,5 a 4,2 s para 6 ms, e
510 ms no PDF que cria o processo.

Cada vaga tem um filho, criado no primeiro uso e reaproveitado (o custo de importar os geradores é pago uma vez). Ele
recebe a função e os argumentos por `pickle` e devolve o PDF ou a exceção: a função precisa ser de módulo, e o que ela
desenha é o mesmo que desenharia aqui. Se a API cair, o cano fecha e o filho termina sozinho.
"""

from __future__ import annotations

import asyncio
import importlib
import multiprocessing
import os
import pickle
import signal
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import lru_cache
from multiprocessing.connection import Connection
from typing import Any

from lxml import etree

from app.consumidores import contexto as contexto_consumidor
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import get_settings
from app.danfe.base import ErroRepresentacao

#: Quanto a importação dos geradores pode levar num filho novo.
PRAZO_DE_PARTIDA_S = 60.0
#: Quanto um pedido espera por vaga, e quantos esperam, antes de a API responder que está ocupada. Quem espera segura uma
#: conexão do banco: a fila fica bem abaixo do pool.
ESPERA_POR_VAGA_S = 20.0
FILA_MAXIMA = 8
#: Quantos pedidos de uma empresa esperam além dos que ela já está gerando: poucos, para a fila não ser toda dela.
FILA_POR_EMPRESA = 3


class _FilhoParado(Exception):
    """O processo filho não partiu ou terminou sem responder (falta de memória, por exemplo)."""


def _enviavel(exc: Exception) -> Exception:
    """A própria exceção, se ela atravessa o cano; senão, uma que atravessa, com o tipo no texto."""
    if isinstance(exc, etree.XMLSyntaxError):
        return ErroRepresentacao(str(exc))
    try:
        pickle.loads(pickle.dumps(exc))  # nosec B301 - o que este processo acabou de serializar
    except Exception:
        return RuntimeError(f"a geração do PDF falhou: {type(exc).__name__}")
    return exc


def _atender(cano: Connection) -> None:
    """Corpo do filho: um pedido por vez, até o cano fechar."""
    os.environ.clear()  # o gerador só desenha: chave-mestra, senha do banco e tokens não são dele
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C é da API, que fecha o cano
    # Antes do primeiro pedido, para a importação não contar no prazo dele.
    importlib.import_module("app.danfe")
    importlib.import_module("app.danfse.service")
    cano.send(None)
    while True:
        try:
            funcao, args, kwargs = cano.recv()
        except EOFError:
            return
        try:
            resposta = (True, funcao(*args, **kwargs))
        except Exception as exc:
            resposta = (False, _enviavel(exc))
        cano.send(resposta)


class _Filho:
    def __init__(self) -> None:
        contexto = multiprocessing.get_context("spawn")
        self._cano, do_filho = contexto.Pipe()
        self.processo = contexto.Process(
            target=_atender, args=(do_filho,), name="gerador-de-pdf", daemon=True
        )
        self.processo.start()
        do_filho.close()
        try:
            self._receber(PRAZO_DE_PARTIDA_S)
        except (TimeoutError, _FilhoParado) as exc:
            self.encerrar()
            raise _FilhoParado from exc

    def _receber(self, prazo_s: float) -> Any:
        try:
            if not self._cano.poll(prazo_s):
                raise TimeoutError
            return self._cano.recv()
        except (EOFError, ConnectionError) as exc:
            raise _FilhoParado from exc

    def gerar(self, pedido: tuple[Any, ...], prazo_s: float) -> tuple[bool, Any]:
        try:
            self._cano.send(pedido)
        except ConnectionError as exc:
            raise _FilhoParado from exc
        resposta: tuple[bool, Any] = self._receber(prazo_s)
        return resposta

    def encerrar(self) -> None:
        self.processo.kill()
        self.processo.join()
        self._cano.close()


class Gerador:
    """As vagas de geração de um processo da API: uma thread espera por um filho.

    Cada empresa usa até `por_empresa` vagas e espera na própria fila: a vaga que sobra atende as outras.
    """

    def __init__(self, vagas: int, prazo_s: float, *, por_empresa: int = 1) -> None:
        self._limite = vagas + FILA_MAXIMA
        self._por_empresa = por_empresa
        self._prazo_s = prazo_s
        self._threads = ThreadPoolExecutor(vagas, thread_name_prefix="gerador-de-pdf")
        self._livres: list[_Filho] = []
        #: Pedidos em curso (gerando ou esperando) e vagas de cada empresa; só enquanto ela tem pedido.
        self._pedidos: Counter[uuid.UUID | None] = Counter()
        self._vagas: dict[uuid.UUID | None, asyncio.Semaphore] = {}

    def _filho(self) -> _Filho:
        with suppress(IndexError):  # lista vazia: nenhum filho livre
            while not (filho := self._livres.pop()).processo.is_alive():
                filho.encerrar()
            return filho
        return _Filho()

    def _no_filho(self, pedido: tuple[Any, ...]) -> tuple[bool, Any]:
        filho = self._filho()
        try:
            resposta = filho.gerar(pedido, self._prazo_s)
        except BaseException:
            filho.encerrar()
            raise
        self._livres.append(filho)
        return resposta

    async def gerar(self, funcao: Callable[..., bytes], /, *args: Any, **kwargs: Any) -> bytes:
        empresa = contexto_consumidor.tenant_atual()
        if (
            self._pedidos.total() >= self._limite
            or self._pedidos[empresa] >= self._por_empresa + FILA_POR_EMPRESA
        ):
            raise _ocupado()
        self._pedidos[empresa] += 1
        vaga = self._vagas.setdefault(empresa, asyncio.Semaphore(self._por_empresa))
        ate = asyncio.get_running_loop().time() + ESPERA_POR_VAGA_S
        try:
            try:
                async with asyncio.timeout_at(ate):
                    await vaga.acquire()
            except TimeoutError as exc:
                raise _ocupado() from exc
            try:
                return await self._gerar(ate, (funcao, args, kwargs))
            finally:
                vaga.release()
        finally:
            self._pedidos[empresa] -= 1
            if not self._pedidos[empresa]:
                del self._pedidos[empresa], self._vagas[empresa]

    async def _gerar(self, ate: float, chamada: tuple[Any, ...]) -> bytes:
        pedido = self._threads.submit(self._no_filho, chamada)
        try:
            resposta = asyncio.wrap_future(pedido)
            await asyncio.wait(
                {resposta}, timeout=max(0.0, ate - asyncio.get_running_loop().time())
            )
            # Só cancela quem ainda está na fila; o que já começou é esperado abaixo, com o prazo dele.
            if pedido.cancel():
                raise _ocupado()
            deu_certo, valor = await resposta
        except TimeoutError as exc:
            raise ErroRepresentacao(
                f"a geração do PDF passou de {self._prazo_s:g} s e foi interrompida"
            ) from exc
        except _FilhoParado as exc:
            raise _ocupado() from exc
        finally:
            pedido.cancel()
        if not deu_certo:
            raise valor
        pdf: bytes = valor
        return pdf

    def encerrar(self) -> None:
        self._threads.shutdown(cancel_futures=True)
        while self._livres:
            self._livres.pop().encerrar()


def _ocupado() -> ErroDeCliente:
    return ErroDeCliente(CodigoErro.GERADOR_DE_PDF_OCUPADO, retry_after=5)


@lru_cache(maxsize=1)
def _gerador() -> Gerador:
    conf = get_settings()
    return Gerador(
        conf.pdf_geracoes_simultaneas,
        conf.pdf_prazo_segundos,
        por_empresa=conf.pdf_geracoes_por_empresa,
    )


async def no_processo(funcao: Callable[..., bytes], /, *args: Any, **kwargs: Any) -> bytes:
    return await _gerador().gerar(funcao, *args, **kwargs)


#: Quem gera de fato. A suíte troca por uma thread, para o dublê e a cobertura valerem; o processo tem teste próprio.
executar: Callable[..., Awaitable[bytes]] = no_processo


async def gerar_pdf(funcao: Callable[..., bytes], /, *args: Any, **kwargs: Any) -> bytes:
    """`funcao(*args, **kwargs)` num processo à parte. **Toda** rota que devolve PDF passa por aqui.

    As exceções da função sobem como subiriam aqui. Passar do prazo é `ErroRepresentacao`; sem vaga, no processo ou no
    limite da empresa, 503.
    """
    return await executar(funcao, *args, **kwargs)


def encerrar() -> None:
    """Encerra os filhos ociosos e espera os que estão gerando (até o prazo). O próximo pedido cria outros."""
    if _gerador.cache_info().currsize:
        _gerador().encerrar()
        _gerador.cache_clear()
