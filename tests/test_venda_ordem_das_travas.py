"""A ordem única das travas da venda (`app.contrato_v2.venda.ORDEM_DAS_TRAVAS`), conferida pelo que cada transação faz.

Cada trava consultiva (`pg_try_advisory_xact_lock`) e cada `SELECT ... FOR UPDATE` dos documentos fiscais é anotada com
a conexão que a pediu; o `COMMIT`/`ROLLBACK` fecha a transação. Dentro de cada transação, a primeira vez que cada trava
aparece tem de seguir a ordem: referência nova, venda, referências que já existem, evento, documento. Um serviço que
inverta (a anterior antes da venda, o documento antes da venda) faz o teste falhar.
"""

from __future__ import annotations

from collections import defaultdict

import pytest
from app.contrato_v2.venda import ORDEM_DAS_TRAVAS
from app.core import idempotencia
from app.db.session import obter_engine
from sqlalchemy import event

from tests.contrato_v2_comum import referencia
from tests.dfe_servicos_comum import DOCUMENTOS
from tests.test_venda_dfe_servicos import _rejeitada
from tests.venda_comum import PEDIDOS, Venda

DEGRAU = {nome: posicao for posicao, nome in enumerate(ORDEM_DAS_TRAVAS)}


class Gravador:
    def __init__(self, nova: set[str]) -> None:
        self.nova = nova
        self.chaves: dict[int, str] = {}
        self.abertas: dict[int, list[tuple[str, str]]] = defaultdict(list)
        self.transacoes: list[list[tuple[str, str]]] = []

    def degrau(self, chave: str) -> str | None:
        if chave.startswith("v2cadeia:"):
            return "venda"
        if chave.startswith(("evento:", "v2ev:")):
            return "evento"
        if chave.startswith("v2:"):
            return (
                "referencia_nova"
                if chave.rsplit(":", 1)[1] in self.nova
                else "referencia_existente"
            )
        return None

    def antes(self, conn, cursor, statement, parameters, context, executemany) -> None:
        dono = id(conn.connection.dbapi_connection)
        texto = statement.lower()
        if "pg_try_advisory_xact_lock" in texto:
            valores = parameters.values() if isinstance(parameters, dict) else parameters or ()
            for valor in valores:
                chave = self.chaves.get(valor)
                if chave is not None and (nome := self.degrau(chave)) is not None:
                    self.abertas[dono].append((nome, chave))
        elif "for update" in texto and "fiscal_documents" in texto:
            self.abertas[dono].append(("documento", "fiscal_documents"))

    def fim(self, conn) -> None:
        dono = id(conn.connection.dbapi_connection)
        if self.abertas.get(dono):
            self.transacoes.append(self.abertas.pop(dono))

    def invertidas(self) -> list[str]:
        erros = []
        for transacao in self.transacoes:
            vistas: set[str] = set()
            maior = -1
            for nome, chave in transacao:
                if chave in vistas:
                    continue
                vistas.add(chave)
                if DEGRAU[nome] < maior:
                    erros.append(
                        f"{nome} ({chave}) depois de {ORDEM_DAS_TRAVAS[maior]}: {transacao}"
                    )
                maior = max(maior, DEGRAU[nome])
        return erros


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


def test_o_gravador_acusa_a_inversao() -> None:
    """O próprio conferente: a anterior antes da venda é inversão."""
    gravador = Gravador({"nova"})
    gravador.transacoes = [
        [("referencia_existente", "v2:nfcom:a"), ("venda", "v2cadeia:nfcom:a")],
        [("referencia_nova", "v2:nfcom:nova"), ("venda", "v2cadeia:nfcom:a"), ("documento", "fd")],
    ]
    assert len(gravador.invertidas()) == 1


async def _substituta(cliente, tenant, doc, gravador, anterior: str):
    from tests.idempotencia_comum import com_chave

    corpo = doc.pedido_v2(ambiente="homologacao", substitui_referencia=anterior)
    gravador.nova.add(corpo["referencia"])
    return await cliente.post(
        f"/v2/{doc.slug}/documentos",
        json=corpo,
        headers=com_chave(tenant["cabecalho"], corpo["referencia"]),
    )


@pytest.mark.parametrize("doc", DOCUMENTOS[:1], ids=["nfcom"])
async def test_substituicao_na_nfcom_segue_a_ordem(
    cliente, sessao_db, transporte_falso, doc, gravador
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    a = await _rejeitada(cliente, tenant, doc, transporte_falso)
    gravador.transacoes.clear()
    resposta = await _substituta(cliente, tenant, doc, gravador, a)
    assert resposta.status_code == 201, resposta.text
    assert any(nome == "venda" for t in gravador.transacoes for nome, _ in t), gravador.transacoes
    assert gravador.invertidas() == []
    # A segunda substituta, recusada, também respeita a ordem.
    segunda = await _substituta(cliente, tenant, doc, gravador, a)
    assert segunda.status_code == 409
    assert gravador.invertidas() == []


@pytest.mark.parametrize("modelo", list(PEDIDOS))
async def test_substituicao_e_recusa_seguem_a_ordem_em_cada_modelo(
    cliente, tenant_pronto, transporte_falso, modelo, gravador
) -> None:
    vendas = Venda(cliente, tenant_pronto, modelo)
    a = await vendas.rejeitada()
    gravador.transacoes.clear()
    for esperado in (201, 409):
        nova = referencia()
        gravador.nova.add(nova)
        _, resposta = await vendas.emitir(referencia=nova, substitui_referencia=a)
        assert resposta.status_code == esperado, resposta.text
    assert any(nome == "venda" for t in gravador.transacoes for nome, _ in t), gravador.transacoes
    assert any(nome == "documento" for t in gravador.transacoes for nome, _ in t)
    assert gravador.invertidas() == []
