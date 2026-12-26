"""Detector de trava de banco durante a rede, para a suíte toda.

Regra do projeto: nada travado no banco enquanto o processo espera o autorizador, a prefeitura, a SEFIN, uma LCR ou o
destino de um webhook. A trilha encadeada (`app.core.auditoria_cadeia.encadear`) pega `SELECT ... FOR UPDATE` na cabeça da
cadeia do tenant e a segura até o fim da transação; quem audita e só depois chama a rede, sem commit no meio, põe na fila
toda operação do tenant que audita, e um autorizador lento para a empresa inteira.

**Quem é conferido.** Só a transação de quem chama a rede: o pool avisa cada conexão que a tarefa atual tem em mãos
(`checkout`/`checkin`), e no ponto da rede uma **segunda conexão** (própria, em autocommit, nunca do pool) olha o que essas
conexões seguram em `pg_locks`. Outra requisição que está entre o `INSERT` da trilha e o `COMMIT` não conta: ela não está
esperando a rede.

**Onde a rede é chamada.** Envelope SOAP do `ClienteSefaz`, driver ABRASF, `em_thread` (cliente síncrono da SEFIN), LCR
fora do cache e o `send` do `httpx` (webhook, consulta de CNPJ e de CEP). Os dublês de transporte ficam abaixo desses
pontos: todo teste que transmite passa por eles, sem cada um precisar lembrar.

**O que é grave.** Cabeça da cadeia de auditoria travada pela transação de quem chama (falha o teste). O resto — outra
trava de linha ou advisory aberta, como o número reservado e a trava de idempotência da operação — é aviso: só falha com
`REDE_SEM_TRAVA=estrito`, e `REDE_SEM_TRAVA=lista` grava tudo em `.cache/rede-sem-trava.txt` sem falhar (levantamento) e soma o custo (conferências e segundos por teste) em
`.cache/rede-sem-trava-custo.txt`.
`REDE_SEM_TRAVA=desligado` apaga o vigia (medição de custo). `REDE_SEM_TRAVA=sensivel` (combina com os outros: `lista,sensivel`) tira o cache
da conferência ICP: toda abertura do certificado confere de novo e, com a LCR fora do ar (o padrão dos testes), audita a
revogação indeterminada antes de assinar e transmitir. É o caso que a produção vê quando o cache vence.

A violação não é lançada no ponto da rede (o fluxo a capturaria e o teste seguiria): vai para uma lista e o teste falha no
fim, com o ponto da rede, o caminho dentro de `app/` e o que está travado.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import time
import traceback
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from sqlalchemy import event
from sqlalchemy.pool import Pool

from tests import suporte

RAIZ = Path(__file__).resolve().parents[1]
ARQUIVO_DA_LISTA = RAIZ / ".cache" / "rede-sem-trava.txt"
ARQUIVO_DO_CUSTO = RAIZ / ".cache" / "rede-sem-trava-custo.txt"

_TRAVAS_DA_TRANSACAO = """
SELECT a.pid,
       a.state,
       extract(epoch FROM now() - a.xact_start) AS segundos,
       coalesce((SELECT array_agg(DISTINCT c.relname ORDER BY c.relname)
                   FROM pg_locks l JOIN pg_class c ON c.oid = l.relation
                  WHERE l.pid = a.pid AND c.relkind = 'r'
                    AND l.mode IN ('RowShareLock', 'RowExclusiveLock', 'ShareRowExclusiveLock', 'ExclusiveLock')),
                '{}') AS tabelas,
       (SELECT count(*) FROM pg_locks l WHERE l.pid = a.pid AND l.locktype = 'advisory') AS advisory
  FROM pg_stat_activity a
 WHERE a.pid = ANY($1::int[])
   AND a.state LIKE 'idle in transaction%'
"""

#: Travas advisory concedidas **neste banco**: `pg_locks` é do servidor inteiro, e outra suíte no mesmo servidor não conta.
TRAVAS_ADVISORY_DO_BANCO = (
    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted "
    "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
)


def _tarefa_atual() -> asyncio.Task[Any] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:  # fora de um loop (engine síncrono em script)
        return None


class ConexoesDaTarefa:
    """Quais conexões do pool cada tarefa do `asyncio` tem em mãos neste instante."""

    def __init__(self) -> None:
        self._por_tarefa: dict[
            int, dict[int, int]
        ] = {}  # tarefa -> {id do registro: pid do servidor}
        self._dona: dict[int, int] = {}  # id do registro -> tarefa

    def ao_pegar(self, dbapi_connection: Any, registro: Any, _proxy: Any) -> None:
        tarefa = _tarefa_atual()
        pid = getattr(
            getattr(dbapi_connection, "_connection", None), "get_server_pid", lambda: None
        )()
        if tarefa is None or pid is None:
            return
        self._por_tarefa.setdefault(id(tarefa), {})[id(registro)] = pid
        self._dona[id(registro)] = id(tarefa)

    def ao_devolver(self, _dbapi_connection: Any, registro: Any) -> None:
        tarefa = self._dona.pop(id(registro), None)
        if tarefa is not None:
            self._por_tarefa.get(tarefa, {}).pop(id(registro), None)

    def pids_da_tarefa_atual(self) -> list[int]:
        tarefa = _tarefa_atual()
        return [] if tarefa is None else sorted(set(self._por_tarefa.get(id(tarefa), {}).values()))


def caminho_em_app() -> str:
    """Quadros de `app/` da pilha atual, do mais externo (a rota) ao ponto da rede."""
    quadros = []
    for quadro in traceback.extract_stack():
        try:
            relativo = Path(quadro.filename).resolve().relative_to(RAIZ).as_posix()
        except ValueError:
            continue
        if relativo.startswith("app/"):
            quadros.append(f"{relativo}:{quadro.name}")
    return " -> ".join(quadros) or "(fora de app/: chamada direta do teste)"


@dataclass
class Vigia:
    """Confere, a cada chamada da rede, o que a transação de quem chama segura no banco."""

    conexoes: ConexoesDaTarefa = field(default_factory=ConexoesDaTarefa)
    graves: dict[str, str] = field(default_factory=dict)
    avisos: dict[str, str] = field(default_factory=dict)
    conferencias: int = 0
    segundos: float = 0.0

    async def conferir(self, onde: str) -> None:
        pids = self.conexoes.pids_da_tarefa_atual()
        if not pids:
            return
        import asyncpg

        inicio = time.perf_counter()
        try:
            conexao = await asyncpg.connect(dsn=suporte.dsn_asyncpg(suporte.url_teste()), timeout=5)
        except (OSError, asyncpg.PostgresError):
            return  # teste sem banco: não há o que conferir
        try:
            linhas = await conexao.fetch(_TRAVAS_DA_TRANSACAO, pids)
        finally:
            await conexao.close()
        self.conferencias += 1
        self.segundos += time.perf_counter() - inicio
        teste = os.environ.get("PYTEST_CURRENT_TEST", "?").split(" ")[0]
        caminho = caminho_em_app()
        for linha in linhas:
            tabelas = list(linha["tabelas"])
            cabecalho = f"rede chamada com a transação aberta: {onde}"
            rodape = f"  caminho: {caminho}\n  teste: {teste}"
            parada = f"transação parada há {linha['segundos']:.2f}s (pid {linha['pid']})"
            if "auditoria_cadeias" in tabelas:
                texto = f"{cabecalho}\n  - {parada} segura a cabeça da cadeia de auditoria do tenant\n{rodape}"
                self.graves.setdefault(f"{onde}|{caminho}", texto)
            elif tabelas or linha["advisory"]:
                segura = ", ".join(tabelas) + (
                    f" e {linha['advisory']} advisory" if linha["advisory"] else ""
                )
                texto = f"{cabecalho}\n  - {parada} segura trava em: {segura}\n{rodape}"
                self.avisos.setdefault(f"{onde}|{caminho}|{segura}", texto)


class _SemCache(dict[str, Any]):
    """Cache que nunca guarda: a conferência ICP roda a cada uso."""

    def get(self, chave: str, padrao: Any = None) -> Any:
        return padrao

    def __setitem__(self, chave: str, valor: Any) -> None:
        return None


def _pedido_http(cliente: Any, request: Any, *_: Any, **__: Any) -> str | None:
    """O cliente do teste fala com o app por ASGI: isso é a requisição, não a rede."""
    if isinstance(cliente._transport_for_url(request.url), httpx.ASGITransport):
        return None
    return f"HTTP {request.method} {request.url.host}"


def _embrulhar(
    original: Callable[..., Awaitable[Any]], vigia: Vigia, descrever: Callable[..., str | None]
) -> Callable[..., Awaitable[Any]]:
    """`descrever` devolve o nome do ponto da rede, ou `None` quando a chamada não sai do processo."""

    async def conferido(*args: Any, **kwargs: Any) -> Any:
        onde = descrever(*args, **kwargs)
        if onde is not None:
            await vigia.conferir(onde)
        return await original(*args, **kwargs)

    conferido.__wrapped__ = original  # type: ignore[attr-defined]
    return conferido


def modos_do_ambiente() -> set[str]:
    return {m for m in os.environ.get("REDE_SEM_TRAVA", "").split(",") if m}


def ligar(monkeypatch: pytest.MonkeyPatch, vigia: Vigia, modos: set[str]) -> None:
    """Põe o vigia em cada ponto de rede (tudo desfeito pelo `monkeypatch` e pelo `desligar`)."""
    if "desligado" in modos:
        return

    import app.main  # noqa: F401 - carrega os módulos que importam `em_thread`
    from app.certificates import conferencia, revogacao
    from app.nfe import transporte as transporte_sefaz
    from app.nfse import executor
    from app.nfse.abrasf204 import driver

    if "sensivel" in modos:
        monkeypatch.setattr(conferencia, "_cache", _SemCache())
    event.listen(Pool, "checkout", vigia.conexoes.ao_pegar)
    event.listen(Pool, "checkin", vigia.conexoes.ao_devolver)

    def sefaz(self: Any, *, url: str, servico: Any, **_: Any) -> str:
        return f"SOAP {getattr(servico, 'nome', servico)} {url}"

    monkeypatch.setattr(
        transporte_sefaz.ClienteSefaz,
        "chamar",
        _embrulhar(transporte_sefaz.ClienteSefaz.chamar, vigia, sefaz),
    )
    monkeypatch.setattr(
        driver.DriverAbrasf204,
        "_executar",
        _embrulhar(
            driver.DriverAbrasf204._executar,
            vigia,
            lambda self, operacao, *_: f"ABRASF {operacao.value} {self._conf.url}",
        ),
    )

    original_thread = getattr(executor.em_thread, "__wrapped__", executor.em_thread)
    em_thread = _embrulhar(
        original_thread, vigia, lambda fn, *_, **__: f"SEFIN {getattr(fn, '__qualname__', fn)}"
    )
    monkeypatch.setattr(executor, "em_thread", em_thread)
    # Os módulos trazem `em_thread` por `from ... import`: todos já carregados (`app.main` importa a aplicação inteira),
    # senão o primeiro teste que os importa fica com o vigia dele para sempre.
    for modulo in list(sys.modules.values()):
        atual = getattr(modulo, "em_thread", None)
        if atual is not None and getattr(atual, "__wrapped__", atual) is original_thread:
            monkeypatch.setattr(modulo, "em_thread", em_thread)

    monkeypatch.setattr(
        httpx.AsyncClient, "send", _embrulhar(httpx.AsyncClient.send, vigia, _pedido_http)
    )

    # LCR: o dublê de `lcr_sem_rede` (ou o do teste) troca `revogacao.transporte`; o vigia entra no `_lcr`, só quando
    # a LCR não está em cache (é aí que a rede seria chamada).
    lcr = revogacao._lcr

    async def lcr_vigiada(url: str, emissor: Any, conf: Any, agora: Any) -> Any:
        guardado = revogacao._cache.get(f"{url}|{emissor.fingerprint(hashes.SHA256()).hex()}")
        if guardado is None or agora >= guardado[2]:
            await vigia.conferir(f"LCR {url}")
        return await lcr(url, emissor, conf, agora)

    monkeypatch.setattr(revogacao, "_lcr", lcr_vigiada)


def desligar(vigia: Vigia) -> None:
    """Tira os ouvintes do `Pool` que `ligar` chegou a registrar (se ele falhou no meio, só alguns existem)."""
    for nome, ouvinte in (
        ("checkout", vigia.conexoes.ao_pegar),
        ("checkin", vigia.conexoes.ao_devolver),
    ):
        if event.contains(Pool, nome, ouvinte):
            event.remove(Pool, nome, ouvinte)


@contextlib.contextmanager
def instalado(monkeypatch: pytest.MonkeyPatch, vigia: Vigia, modos: set[str]) -> Iterator[None]:
    """`ligar` e, ao sair (ou se `ligar` falhar depois de registrar os ouvintes), `desligar`."""
    try:
        ligar(monkeypatch, vigia, modos)
        yield
    finally:
        if "desligado" not in modos:
            desligar(vigia)


@pytest.fixture(autouse=True)
def rede_sem_trava(monkeypatch: pytest.MonkeyPatch) -> Iterator[Vigia]:
    """Liga o vigia em todo ponto de rede e falha o teste que chamou a rede com o banco travado."""
    vigia = Vigia()
    modos = modos_do_ambiente()
    with instalado(monkeypatch, vigia, modos):
        yield vigia
    if "desligado" not in modos:
        _concluir(vigia, modos)


def _concluir(vigia: Vigia, modos: set[str]) -> None:
    if "lista" in modos and vigia.conferencias:
        ARQUIVO_DO_CUSTO.parent.mkdir(parents=True, exist_ok=True)
        teste = os.environ.get("PYTEST_CURRENT_TEST", "?").split(" ")[0]
        with ARQUIVO_DO_CUSTO.open("a", encoding="utf-8") as saida:
            saida.write(f"{vigia.conferencias}\t{vigia.segundos:.4f}\t{teste}\n")
    achados = {**vigia.graves, **(vigia.avisos if modos & {"estrito", "lista"} else {})}
    if not achados:
        return
    texto = "\n\n".join(achados.values())
    if "lista" in modos:
        todos = "\n\n".join([*vigia.graves.values(), *vigia.avisos.values()])
        ARQUIVO_DA_LISTA.parent.mkdir(parents=True, exist_ok=True)
        with ARQUIVO_DA_LISTA.open("a", encoding="utf-8") as saida:
            saida.write(todos + "\n\n")
        return
    pytest.fail(texto, pytrace=False)
