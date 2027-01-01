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
from collections.abc import Awaitable, Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
from multiprocessing.connection import Connection
from typing import Any

from lxml import etree

from app.consumidores import contexto as contexto_consumidor
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import get_settings
from app.danfe import avisos_do_impresso
from app.danfe.base import ErroRepresentacao
from app.db.models.consumidor import CONSUMIDOR_PADRAO_ID

#: O que o filho que desenha importa, e como o erro chama o trabalho dele.
GERADORES = ("app.danfe", "app.danfse.service")
GERACAO_DO_PDF = "a geração do PDF"
#: Quanto a importação dos geradores pode levar num filho novo.
PRAZO_DE_PARTIDA_S = 60.0
#: Quanto um pedido espera por vaga, e quantos esperam, antes de a API responder que está ocupada. Quem espera segura uma
#: conexão do banco: a fila fica bem abaixo do pool.
ESPERA_POR_VAGA_S = 20.0
FILA_MAXIMA = 8
#: Quantos pedidos de uma empresa esperam além dos que ela já está gerando: poucos, para a fila não ser toda dela.
FILA_POR_EMPRESA = 3
#: O mesmo para o consumidor, somadas as empresas dele. Com as vagas padrão, sobra na fila do processo o lugar de outra empresa.
FILA_POR_CONSUMIDOR = 5

#: `("empresa", id)` ou `("consumidor", id)`. Fora de requisição autenticada a empresa é `None`.
_Chave = tuple[str, uuid.UUID | None]


class _FilhoParado(Exception):
    """O processo filho não partiu ou terminou sem responder (falta de memória, por exemplo)."""


def _enviavel(exc: Exception, trabalho: str) -> Exception:
    """A própria exceção, se ela atravessa o cano; senão, uma que atravessa, com o tipo no texto."""
    if isinstance(exc, etree.XMLSyntaxError):
        return ErroRepresentacao(str(exc))
    try:
        pickle.loads(pickle.dumps(exc))  # nosec B301 - o que este processo acabou de serializar
    except Exception:
        return RuntimeError(f"{trabalho} falhou: {type(exc).__name__}")
    return exc


def _atender(
    cano: Connection, modulos: Sequence[str] = GERADORES, trabalho: str = GERACAO_DO_PDF
) -> None:
    """Corpo do filho: um pedido por vez, até o cano fechar."""
    os.environ.clear()  # só desenha ou calcula: chave-mestra, senha do banco e tokens não são dele
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C é da API, que fecha o cano
    # Antes do primeiro pedido, para a importação não contar no prazo dele.
    for modulo in modulos:
        importlib.import_module(modulo)
    cano.send(None)
    while True:
        try:
            funcao, args, kwargs = cano.recv()
        except EOFError:
            return
        resposta: tuple[bool, Any]
        try:
            # O que o gerador anota como ausente nasce neste processo: volta junto com o PDF.
            with avisos_do_impresso.coletar() as ausentes:
                resposta = (True, (funcao(*args, **kwargs), ausentes))
        except Exception as exc:
            resposta = (False, _enviavel(exc, trabalho))
        cano.send(resposta)


class _Filho:
    def __init__(self, modulos: Sequence[str], trabalho: str) -> None:
        contexto = multiprocessing.get_context("spawn")
        self._cano, do_filho = contexto.Pipe()
        self.processo = contexto.Process(
            target=_atender, args=(do_filho, modulos, trabalho), name=trabalho, daemon=True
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


@dataclass
class _Cota:
    """O que uma empresa ou um consumidor ocupa: vagas de geração e pedidos em curso (gerando ou esperando)."""

    vagas: asyncio.Semaphore
    pedidos: int = 0


class Gerador:
    """As vagas de geração de um processo da API: uma thread espera por um filho.

    Cada empresa usa até `por_empresa` vagas e cada consumidor até `por_consumidor`, somadas as empresas dele, e esperam na
    própria fila: a vaga que sobra atende os outros.
    """

    #: O que o filho importa antes do primeiro pedido, e como o erro chama o trabalho dele.
    modulos: Sequence[str] = GERADORES
    trabalho = GERACAO_DO_PDF

    def __init__(
        self,
        vagas: int,
        prazo_s: float,
        *,
        por_empresa: int = 1,
        por_consumidor: int = 1,
        ocupado: CodigoErro = CodigoErro.GERADOR_DE_PDF_OCUPADO,
    ) -> None:
        self._codigo_ocupado = ocupado
        self._limite = vagas + FILA_MAXIMA
        self._por_empresa = por_empresa
        self._por_consumidor = por_consumidor
        self._prazo_s = prazo_s
        self._threads = ThreadPoolExecutor(vagas, thread_name_prefix="gerador-de-pdf")
        self._livres: list[_Filho] = []
        self._pedidos = 0
        #: Só de quem tem pedido em curso.
        self._cotas: dict[_Chave, _Cota] = {}

    def _filho(self) -> _Filho:
        with suppress(IndexError):  # lista vazia: nenhum filho livre
            while not (filho := self._livres.pop()).processo.is_alive():
                filho.encerrar()
            return filho
        return _Filho(self.modulos, self.trabalho)

    def _no_filho(self, pedido: tuple[Any, ...]) -> tuple[bool, Any]:
        filho = self._filho()
        try:
            resposta = filho.gerar(pedido, self._prazo_s)
        except BaseException:
            filho.encerrar()
            raise
        self._livres.append(filho)
        return resposta

    def _limites(self) -> dict[_Chave, tuple[int, int]]:
        """Vagas e fila de cada cota deste pedido: a da empresa, a do dono dela e a do vinculado que age, se for um.

        A ordem é a mesma em todo pedido, para dois deles não esperarem um pelo outro, e a empresa vem primeiro, para quem
        espera por ela não segurar vaga do consumidor.
        """
        # Empresa do consumidor padrão não tem consumidor de verdade: ele reúne todas as que não disseram o seu.
        consumidores = {contexto_consumidor.dono_atual(), contexto_consumidor.atual()} - {
            None,
            CONSUMIDOR_PADRAO_ID,
        }
        return {
            ("empresa", contexto_consumidor.tenant_atual()): (self._por_empresa, FILA_POR_EMPRESA)
        } | {
            ("consumidor", c): (self._por_consumidor, FILA_POR_CONSUMIDOR)
            for c in sorted(consumidores, key=str)
        }

    async def gerar[T](self, funcao: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
        limites = self._limites()
        if self._pedidos >= self._limite or any(
            chave in self._cotas and self._cotas[chave].pedidos >= vagas + fila
            for chave, (vagas, fila) in limites.items()
        ):
            raise self._sem_vaga()
        self._pedidos += 1
        cotas = [
            self._cotas.setdefault(chave, _Cota(asyncio.Semaphore(vagas)))
            for chave, (vagas, _) in limites.items()
        ]
        for cota in cotas:
            cota.pedidos += 1
        ate = asyncio.get_running_loop().time() + ESPERA_POR_VAGA_S
        tomadas: list[_Cota] = []

        def soltar(fim: asyncio.Future[Any] | None = None) -> None:
            if fim is not None and not fim.cancelled():
                fim.exception()  # quem pediu pode ter ido embora: o erro não fica sem leitor
            for cota in tomadas:
                cota.vagas.release()
            self._pedidos -= 1
            for chave, cota in zip(limites, cotas, strict=True):
                cota.pedidos -= 1
                if not cota.pedidos:
                    del self._cotas[chave]

        try:
            async with asyncio.timeout_at(ate):
                for cota in cotas:
                    await cota.vagas.acquire()
                    tomadas.append(cota)
            pedido = self._threads.submit(self._no_filho, (funcao, args, kwargs))
        except TimeoutError as exc:
            soltar()
            raise self._sem_vaga() from exc
        except BaseException:
            soltar()
            raise
        # A vaga volta quando o filho termina, e não quando quem pediu desiste: até lá o filho segue ocupado.
        fim = asyncio.wrap_future(pedido)
        fim.add_done_callback(soltar)
        resultado: T = await self._resultado(pedido, fim, ate)
        return resultado

    async def rodar[T](self, funcao: Callable[..., T], /, *args: Any) -> T:
        """`gerar` com o nome de quem não desenha PDF: o inventário dos geradores procura por `gerar`."""
        return await self.gerar(funcao, *args)

    async def _resultado(
        self, pedido: Future[tuple[bool, Any]], fim: asyncio.Future[tuple[bool, Any]], ate: float
    ) -> Any:
        try:
            await asyncio.wait({fim}, timeout=max(0.0, ate - asyncio.get_running_loop().time()))
            # Só cancela quem ainda está na fila; o que já começou é esperado, com o prazo dele.
            na_fila = pedido.cancel()
            await asyncio.wait({fim})
            if na_fila:
                raise self._sem_vaga()
            deu_certo, valor = fim.result()
        except TimeoutError as exc:
            raise self._passou_do_prazo() from exc
        except _FilhoParado as exc:
            raise self._sem_vaga() from exc
        finally:
            pedido.cancel()
        if not deu_certo:
            raise valor
        pdf, ausentes = valor
        avisos_do_impresso.registrar_ausentes(ausentes)
        return pdf

    def _sem_vaga(self) -> ErroDeCliente:
        return _ocupado(self._codigo_ocupado)

    def _passou_do_prazo(self) -> Exception:
        return ErroRepresentacao(
            f"{self.trabalho} passou de {self._prazo_s:g} s e foi interrompida"
        )

    def encerrar(self) -> None:
        self._threads.shutdown(cancel_futures=True)
        while self._livres:
            self._livres.pop().encerrar()


def _ocupado(codigo: CodigoErro = CodigoErro.GERADOR_DE_PDF_OCUPADO) -> ErroDeCliente:
    return ErroDeCliente(codigo, retry_after=5)


class EmThread(Gerador):
    """As mesmas vagas, filas e cotas, com o trabalho na própria thread: para o que é curto e solta o GIL, como
    decodificar uma imagem. Não há prazo que interrompa a thread; quem usa limita o tamanho do trabalho antes.
    """

    def _no_filho(self, pedido: tuple[Any, ...]) -> tuple[bool, Any]:
        funcao, args, kwargs = pedido
        try:
            return True, (funcao(*args, **kwargs), [])
        except Exception as exc:
            return False, exc


@lru_cache(maxsize=1)
def _gerador() -> Gerador:
    conf = get_settings()
    return Gerador(
        conf.pdf_geracoes_simultaneas,
        conf.pdf_prazo_segundos,
        por_empresa=conf.pdf_geracoes_por_empresa,
        por_consumidor=conf.pdf_geracoes_por_consumidor,
    )


async def no_processo(funcao: Callable[..., bytes], /, *args: Any, **kwargs: Any) -> bytes:
    return await _gerador().gerar(funcao, *args, **kwargs)


#: Quem gera de fato. A suíte troca por uma thread, para o dublê e a cobertura valerem; o processo tem teste próprio.
executar: Callable[..., Awaitable[bytes]] = no_processo


async def gerar_pdf(funcao: Callable[..., bytes], /, *args: Any, **kwargs: Any) -> bytes:
    """`funcao(*args, **kwargs)` num processo à parte. **Toda** rota que devolve PDF passa por aqui.

    As exceções da função sobem como subiriam aqui. Passar do prazo é `ErroRepresentacao`; sem vaga, no processo ou no
    limite da empresa ou do consumidor, 503.
    """
    return await executar(funcao, *args, **kwargs)


def encerrar() -> None:
    """Encerra os filhos ociosos e espera os que estão gerando (até o prazo). O próximo pedido cria outros."""
    if _gerador.cache_info().currsize:
        _gerador().encerrar()
        _gerador.cache_clear()
