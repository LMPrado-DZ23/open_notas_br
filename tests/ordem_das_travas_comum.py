"""O gravador das travas por transação, que confere a ordem única (`app.contrato_v2.venda.ORDEM_DAS_TRAVAS`) no caminho que o
teste exercita. O módulo de teste importa a fixture `gravador`."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Awaitable, Callable

import pytest
from app.contrato_v2.venda import ORDEM_DAS_TRAVAS
from app.core import idempotencia
from app.db.session import obter_engine
from sqlalchemy import event

#: As linhas da ordem: tabela -> degrau.
LINHAS = {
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
DEGRAU = {nome: posicao for posicao, nome in enumerate(ORDEM_DAS_TRAVAS)}


GRAVACAO = "gravação do pedido de evento"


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
        if "pg_try_advisory_xact_lock" in texto:
            valores = parameters.values() if isinstance(parameters, dict) else parameters or ()
            for valor in valores:
                chave = self.chaves.get(valor)
                if chave is not None and (nome := self.degrau(chave)) is not None:
                    self.abertas[dono].append((nome, chave))
        elif "for update" in texto:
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

    def invertidas(self) -> list[str]:
        erros = []
        for transacao in self.transacoes:
            vistas: set[str] = set()
            maior = -1
            for nome, chave in transacao:
                if chave in vistas:
                    continue
                if chave == GRAVACAO and not {"fiscal_documents", "documentos_v2"} <= vistas:
                    erros.append(f"pedido gravado sem o documento e o registro: {transacao}")
                vistas.add(chave)
                if DEGRAU[nome] < maior:
                    erros.append(
                        f"{nome} ({chave}) depois de {ORDEM_DAS_TRAVAS[maior]}: {transacao}"
                    )
                maior = max(maior, DEGRAU[nome])
        return erros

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
    motor = obter_engine().sync_engine
    event.listen(motor, "before_cursor_execute", gravador.antes)
    event.listen(motor, "commit", gravador.fim)
    event.listen(motor, "rollback", gravador.fim)
    yield gravador
    event.remove(motor, "before_cursor_execute", gravador.antes)
    event.remove(motor, "commit", gravador.fim)
    event.remove(motor, "rollback", gravador.fim)
