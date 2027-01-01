"""O gravador das travas por transação, que confere a ordem única (`app.contrato_v2.venda.ORDEM_DAS_TRAVAS`) no caminho que o
teste exercita. O módulo de teste importa a fixture `gravador`.

Na frente dela vêm a empresa e as credenciais (`app.db.empresa_travada`): quem as trava o faz antes de tudo."""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import pytest
from app.contrato_v2.venda import ORDEM_DAS_TRAVAS
from app.core import idempotencia
from app.db.session import obter_engine, obter_sessionmaker, obter_sessionmaker_trilha
from sqlalchemy import event, text
from sqlalchemy.util import await_only

from tests.trava_controlada import ate

ORDEM = ("empresa", "credencial", *ORDEM_DAS_TRAVAS)
#: Na NFS-e o desfecho é da fatura, travada antes do documento e do registro.
ORDEM_DA_NFSE = (
    *ORDEM[: ORDEM.index("documento")],
    "fatura",
    *(nome for nome in ORDEM[ORDEM.index("documento") :] if nome != "fatura"),
)

#: As linhas da ordem: tabela -> degrau.
LINHAS = {
    "tenants": "empresa",
    "chaves_tenant": "credencial",
    "vinculos_consumidor": "credencial",
    "documentos_contingencia": "contingencia",
    "fiscal_documents": "documento",
    "documentos_v2": "registro",
    "eventos_v2": "linha_do_pedido",
    "invoices": "fatura",
    "auditoria_cadeias": "trilha",
}
GRAVA_PEDIDO = re.compile(r"(insert into|update|delete from) eventos_v2\b")
#: O contador é travado pela própria gravação: a reserva, a trava sem reserva e o ajuste.
GRAVA_CONTADOR = re.compile(r"(insert into|update) numeracao_identidade\b")
#: A gravação de uma linha que já existia também a trava, como o `FOR UPDATE`.
GRAVA_LINHA = re.compile(rf"update ({'|'.join(LINHAS)})\b")
INSERE_LINHA = re.compile(rf"insert into ({'|'.join(LINHAS)})\b")


GRAVACAO = "gravação do pedido de evento"


def _invertida(transacao: list[tuple[str, str]], ordem: Sequence[str]) -> list[str]:
    erros = []
    vistas: set[str] = set()
    maior = -1
    for nome, chave in transacao:
        if chave in vistas:
            continue
        if chave == GRAVACAO and not {"fiscal_documents", "documentos_v2"} <= vistas:
            erros.append(f"pedido gravado sem o documento e o registro: {transacao}")
        vistas.add(chave)
        degrau = ordem.index(nome)
        if degrau < maior:
            erros.append(f"{nome} ({chave}) depois de {ordem[maior]}: {transacao}")
        maior = max(maior, degrau)
    return erros


class Gravador:
    def __init__(self, nova: set[str]) -> None:
        self.nova = nova
        self.pausado = False
        self.chaves: dict[int, str] = {}
        self.abertas: dict[int, list[tuple[str, str]]] = defaultdict(list)
        self.transacoes: list[list[tuple[str, str]]] = []
        #: O que cada transação inseriu: gravar de novo a linha que ninguém mais vê não disputa trava.
        self.inseridos: dict[int, set[str]] = defaultdict(set)

    def degrau(self, chave: str) -> str | None:
        if chave.startswith("v2cadeia:"):
            return "venda"
        if chave.startswith("v2ev:"):
            return "pedido_de_evento"
        if chave.startswith("evento:"):
            return "evento"
        if chave.startswith("contingencia:"):
            return "chave_em_contingencia"
        if chave.startswith(("v2num:", "serie-cpf:")):
            return "contador"
        if chave.startswith("v2:"):
            return (
                "referencia_nova"
                if chave.rsplit(":", 1)[1] in self.nova
                else "referencia_existente"
            )
        return None

    def antes(self, conn, cursor, statement, parameters, context, executemany) -> None:
        if self.pausado:
            return
        dono = id(conn.connection.dbapi_connection)
        texto = statement.lower()
        # Só a trava exclusiva: a compartilhada é da consulta da prova (`app.contrato_v2.processamento`), leva a lista de
        # chaves num parâmetro só e não entra na ordem.
        if "pg_try_advisory_xact_lock(" in texto:
            valores = parameters.values() if isinstance(parameters, dict) else parameters or ()
            for valor in valores:
                chave = self.chaves.get(valor)
                if chave is not None and (nome := self.degrau(chave)) is not None:
                    self.abertas[dono].append((nome, chave))
        elif "for update" in texto or "for no key update" in texto:
            # A subconsulta não trava as linhas dela.
            while (sem := re.sub(r"\([^()]*\)", "", texto)) != texto:
                texto = sem
            for tabela, nome in LINHAS.items():
                if re.search(rf"\bfrom {tabela}\b", texto):
                    self.abertas[dono].append((nome, tabela))
        elif GRAVA_CONTADOR.match(texto):
            self.abertas[dono].append(("contador", "numeracao_identidade"))
        elif GRAVA_PEDIDO.match(texto):
            self.abertas[dono].append(("linha_do_pedido", GRAVACAO))
        elif INSERE_LINHA.match(texto):
            for linha in parameters if executemany else [parameters]:
                self.inseridos[dono].update(map(str, linha))
        elif gravada := GRAVA_LINHA.match(texto):
            tabela = gravada[1]
            # O `id` do `WHERE` é o último parâmetro do `UPDATE` do ORM.
            for linha in parameters if executemany else [parameters]:
                if str(linha[-1]) not in self.inseridos[dono]:
                    self.abertas[dono].append((LINHAS[tabela], tabela))

    def fim(self, conn) -> None:
        dono = id(conn.connection.dbapi_connection)
        self.inseridos.pop(dono, None)
        if self.abertas.get(dono):
            self.transacoes.append(self.abertas.pop(dono))

    async def passar_o_tempo(self, envelhecer: Callable[[], Awaitable[None]]) -> None:
        """`envelhecer` grava os pedidos por fora do motor: não é uma transação dele."""
        self.pausado = True
        await envelhecer()
        self.pausado = False

    def invertidas(self, ordem: Sequence[str] = ORDEM) -> list[str]:
        return [erro for transacao in self.transacoes for erro in _invertida(transacao, ordem)]

    def conferir_com_a_nfse(self) -> None:
        """Cada transação segue a ordem única ou a da NFS-e."""
        erradas = [
            transacao
            for transacao in self.transacoes
            if _invertida(transacao, ORDEM) and _invertida(transacao, ORDEM_DA_NFSE)
        ]
        assert not erradas, erradas

    def conferir_o_contador(self) -> None:
        """O caminho exercitado travou o contador da numeração, e na ordem."""
        feitas = {par for transacao in self.transacoes for par in transacao}
        assert ("contador", "numeracao_identidade") in feitas, self.transacoes
        assert not (erros := self.invertidas()), erros


@pytest.fixture
def gravador(monkeypatch):
    nova: set[str] = set()
    gravador = Gravador(nova)
    original = idempotencia.identificador

    def anotado(tenant_id, chave):
        valor = original(tenant_id, chave)
        gravador.chaves[valor] = chave
        return valor

    monkeypatch.setattr(idempotencia, "identificador", anotado)
    # A trilha à parte tem o motor dela.
    ouvidos = [
        (motor.sync_engine, *ouvido)
        for motor in (obter_engine(), obter_sessionmaker_trilha().kw["bind"])
        for ouvido in (
            ("before_cursor_execute", gravador.antes),
            ("commit", gravador.fim),
            ("rollback", gravador.fim),
        )
    ]
    for ouvido in ouvidos:
        event.listen(*ouvido)
    yield gravador
    for ouvido in ouvidos:
        event.remove(*ouvido)


async def com_o_outro_esperando(
    primeiro: Awaitable[Any], trava: Callable[[str], object], outro: Callable[[], Awaitable[Any]]
) -> list[Any]:
    """Roda `primeiro` e, com a trava do comando que `trava` reconhece já na mão dele, começa `outro`; `primeiro` só segue
    quando `outro` espera no banco."""
    com_a_trava, outros = asyncio.Event(), []

    async def ate_o_outro_esperar() -> None:
        com_a_trava.set()
        async with obter_sessionmaker()() as sessao:
            while not await sessao.scalar(text("SELECT count(*) FROM pg_locks WHERE NOT granted")):
                assert not (outros and outros[0].done()), outros[0].result()
                await asyncio.sleep(0.01)

    def depois(conn, cursor, statement, parameters, context, executemany) -> None:
        if not com_a_trava.is_set() and trava(statement.lower()):
            await_only(ate_o_outro_esperar())

    motor = obter_engine().sync_engine
    event.listen(motor, "after_cursor_execute", depois)
    try:
        tarefa = asyncio.ensure_future(primeiro)
        await ate(com_a_trava, tarefa)
        outros.append(asyncio.ensure_future(outro()))
        return await asyncio.wait_for(asyncio.gather(tarefa, *outros), 60)
    finally:
        event.remove(motor, "after_cursor_execute", depois)
